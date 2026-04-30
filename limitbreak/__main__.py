"""Run with: python -m limitbreak"""

from __future__ import annotations

import argparse

import uvicorn

from .config import settings


def main() -> None:
    p = argparse.ArgumentParser(prog="limitbreak", description="limit-break gateway")
    p.add_argument("--host", default=settings.host)
    p.add_argument("--port", type=int, default=settings.port)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--log-level", default=settings.log_level)
    args = p.parse_args()

    uvicorn.run(
        "limitbreak.server:app",
        host=args.host,
        port=args.port,
        workers=args.workers,
        log_level=args.log_level,
        access_log=False,
    )


if __name__ == "__main__":
    main()
