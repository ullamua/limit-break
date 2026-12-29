"""The limitbreak command."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time

from . import __version__, jobs, operations
from .config import LOOPBACK, settings
from .db import db
from .privacy import fingerprint
from .proxies import pool


def _print(value) -> None:
    print(json.dumps(value, indent=2, default=str))


def _when(timestamp: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp)) if timestamp else "never"


def serve(args) -> None:
    import uvicorn

    problem = settings.startup_problem(args.host)
    if problem:
        sys.exit(f"error: {problem}")
    if args.host not in LOOPBACK and not settings.api_key_set:
        logging.getLogger("limitbreak").warning(
            "listening on %s without LIMITBREAK_API_KEYS: anyone who can reach this "
            "port can use the gateway", args.host)
    uvicorn.run("limitbreak.server:app", host=args.host, port=args.port, workers=args.workers,
                log_level=args.log_level, access_log=False)


def _request_data(args) -> dict:
    data: dict = {"url": args.url, "method": args.method, "session_id": args.session,
                  "route": args.route, "use_proxy": args.route not in (None, "direct")}
    if args.header:
        data["headers"] = dict(h.split(":", 1) for h in args.header)
        data["headers"] = {k.strip(): v.strip() for k, v in data["headers"].items()}
    if args.data is not None:
        data["body"] = args.data
    return data


def one_shot(args) -> None:
    data = _request_data(args)
    if args.command == "extract":
        data["rules"] = dict(rule.split("=", 1) for rule in args.rule or [])
        data["profile"] = args.profile

    async def run():
        pool.load_configured()
        return await operations.run(args.command, data, fingerprint(None))

    try:
        result = asyncio.run(run())
    except (ValueError, RuntimeError) as error:
        sys.exit(f"error: {error}")
    if args.command == "fetch" and not args.json:
        sys.stdout.write(result["body"])
        print(f"\n{result['outcome']} {result['status']} in {result['ms']:.0f} ms, "
              f"trace {result['trace_id']}", file=sys.stderr)
    else:
        _print(result)
    sys.exit(0 if result["outcome"] == "ok" else 1)


def solve(args) -> None:
    """Open a window, let the person pass the check, keep the session."""
    from urllib.parse import urlsplit

    settings.handoff_window = True
    settings.handoff_keep_open = args.keep_open
    if args.timeout:
        settings.handoff_timeout = args.timeout
    session = args.session or urlsplit(args.url).hostname

    async def run():
        from .browser.engine import window

        try:
            return await operations.run("fetch", {
                "url": args.url, "session_id": session, "force_solver": "window",
                "use_proxy": False}, fingerprint(None))
        finally:
            await window.close()

    print("A browser window will open. Pass the check there, or close it to give up.",
          file=sys.stderr)
    try:
        result = asyncio.run(run())
    except (ValueError, RuntimeError) as error:
        sys.exit(f"error: {error}")
    if result["outcome"] != "ok":
        sys.exit(f"not solved: {result['outcome']} (status {result['status']})")
    print(f"done, cookies are saved in session '{session}'")


def proxy(args) -> None:
    if args.action == "stats":
        _print(pool.stats())
    elif args.action == "list":
        for row in pool.listing(args.limit):
            state = "quarantined" if row["quarantined"] else (
                "cooling" if row["cooling_down"] else "healthy" if row["healthy"] else "down")
            rate = row["content_success_rate"]
            print(f"{row['id']}  {row['tier']:8} {state:11} p50={row['p50_ms'] or '-'} "
                  f"ok={'-' if rate is None else f'{rate:.0%}'}  {row['proxy']}")
    elif args.action == "add":
        if not args.value or not pool.add(args.value, tier=args.tier, region=args.region):
            sys.exit("error: expected something like http://user:pass@host:port")
        print("added")
    elif args.action == "remove":
        print("removed" if pool.remove(args.value or "") else "no such proxy")
    else:
        async def test():
            from .proxies import parse_proxy

            if args.value:
                parsed = parse_proxy(args.value)
                if not parsed:
                    sys.exit("error: not a proxy URL")
                return [await pool.healthcheck_one(parsed[0])]
            pool.load_configured()
            rows = db.all("SELECT url FROM proxies WHERE tier <> 'public' LIMIT 50")
            return await asyncio.gather(*(pool.healthcheck_one(r["url"]) for r in rows))

        _print(asyncio.run(test()))


def job(args) -> None:
    if args.action == "list":
        for row in db.all("SELECT id, action, status, done, failed, total, created_at FROM jobs "
                          "ORDER BY created_at DESC LIMIT 50"):
            print(f"{row['id']}  {row['status']:10} {row['action']:8} "
                  f"{row['done']} ok, {row['failed']} failed of {row['total']}  "
                  f"{_when(row['created_at'])}")
        return
    row = db.one("SELECT owner FROM jobs WHERE id = ?", (args.id or "",))
    if not row:
        sys.exit("error: no such job")
    if args.action == "show":
        _print(jobs.get(row["owner"], args.id, limit=200))
    else:
        _print(jobs.cancel(row["owner"], args.id))


def worker(args) -> None:
    """Run job workers without the HTTP API."""
    from .plugins import registry

    async def run():
        registry.load()
        db.init()
        await pool.start()
        jobs.workers.start(args.concurrency)
        logging.getLogger("limitbreak").info("running %d job workers", args.concurrency)
        try:
            await asyncio.Event().wait()
        finally:
            await jobs.workers.stop()
            await pool.stop()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


def browser_worker(args) -> None:
    import uvicorn

    if args.host not in LOOPBACK and not settings.browser_worker_token:
        sys.exit("error: set LIMITBREAK_BROWSER_WORKER_TOKEN before listening beyond localhost")
    uvicorn.run("limitbreak.browser.worker:app", host=args.host, port=args.port, access_log=False)


def backup(args) -> None:
    db.backup(args.destination)
    print(f"database copied to {args.destination}")
    if not settings.secret_key:
        print(f"keep {settings.db_path}.key too: sessions and jobs cannot be read without it")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="limitbreak", description="limit-break gateway")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")

    command = commands.add_parser("serve", help="run the gateway (the default)")
    command.add_argument("--host", default=settings.host)
    command.add_argument("--port", type=int, default=settings.port)
    command.add_argument("--workers", type=int, default=1)
    command.add_argument("--log-level", default=settings.log_level)
    command.set_defaults(run=serve)

    for name, text in (("fetch", "fetch a URL"), ("extract", "fetch and apply rules"),
                       ("inspect", "fetch and describe the content")):
        command = commands.add_parser(name, help=text)
        command.add_argument("url")
        command.add_argument("-X", "--method", default="GET")
        command.add_argument("-H", "--header", action="append", metavar="'Name: value'")
        command.add_argument("-d", "--data")
        command.add_argument("--session")
        command.add_argument("--route", choices=["auto", "direct", "strict", "pinned", "failover"])
        command.add_argument("--json", action="store_true", help="print the whole reply")
        if name == "extract":
            command.add_argument("-r", "--rule", action="append", metavar="field=css:h1")
            command.add_argument("--profile")
        command.set_defaults(run=one_shot)

    command = commands.add_parser("solve", help="pass a site's check yourself in a window")
    command.add_argument("url")
    command.add_argument("--session", help="where to keep the cookies (default: the host)")
    command.add_argument("--timeout", type=int, help="seconds to wait for you")
    command.add_argument("--keep-open", action="store_true",
                         help="stay open until you close it, for example to log in")
    command.set_defaults(run=solve)

    command = commands.add_parser("proxy", help="inspect and manage proxies")
    command.add_argument("action", choices=["list", "stats", "test", "add", "remove"])
    command.add_argument("value", nargs="?", help="proxy URL or id")
    command.add_argument("--tier", choices=["user", "managed"], default="user")
    command.add_argument("--region")
    command.add_argument("--limit", type=int, default=50)
    command.set_defaults(run=proxy)

    command = commands.add_parser("jobs", help="inspect background jobs")
    command.add_argument("action", choices=["list", "show", "cancel"])
    command.add_argument("id", nargs="?")
    command.set_defaults(run=job)

    command = commands.add_parser("worker", help="run job workers only")
    command.add_argument("--concurrency", type=int, default=max(1, settings.job_workers))
    command.set_defaults(run=worker)

    command = commands.add_parser("browser-worker", help="run the isolated browser service")
    command.add_argument("--host", default="127.0.0.1")
    command.add_argument("--port", type=int, default=8090)
    command.set_defaults(run=browser_worker)

    command = commands.add_parser("doctor", help="check the setup")
    command.add_argument("--offline", action="store_true", help="skip network checks")
    command.set_defaults(run=lambda args: sys.exit(_doctor(args)))

    command = commands.add_parser("benchmark", help="load test against a local fixture")
    command.add_argument("--levels", default="1,10,25,50,100")
    command.add_argument("--requests", type=int, default=300, help="requests per level")
    command.add_argument("--duration", type=int, default=0, help="soak for this many seconds")
    command.add_argument("--json", action="store_true")
    command.set_defaults(run=_benchmark)

    command = commands.add_parser("backup", help="copy the SQLite database safely")
    command.add_argument("destination")
    command.set_defaults(run=backup)

    command = commands.add_parser("migrate", help="create or upgrade the database")
    command.set_defaults(run=lambda args: (db.init(), print(f"{db.kind} database is ready")))

    command = commands.add_parser("openapi", help="print the API specification")
    command.set_defaults(run=_openapi)
    return parser


def _doctor(args) -> int:
    from .doctor import run

    return run(offline=args.offline)


def _benchmark(args) -> None:
    from .benchmark import run

    run(levels=[int(n) for n in args.levels.split(",")], requests=args.requests,
        duration=args.duration, as_json=args.json)


def _openapi(args) -> None:
    from .server import app

    print(json.dumps(app.openapi(), indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    # "limitbreak --port 9000" keeps working without naming the serve command.
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version")):
        argv.insert(0, "serve")
    args = build_parser().parse_args(argv)
    args.run(args)
