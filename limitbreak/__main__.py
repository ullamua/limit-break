"""Run with: python -m limitbreak"""

from __future__ import annotations

import argparse
import logging

import uvicorn

from .config import settings

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def main() -> None:
    parser = argparse.ArgumentParser(prog="limitbreak", description="limit-break gateway")
    parser.add_argument("--host", default=settings.host)
    parser.add_argument("--port", type=int, default=settings.port)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--log-level", default=settings.log_level)
    args = parser.parse_args()

    if args.host not in LOOPBACK and not settings.api_key_set:
        logging.getLogger("limitbreak").warning(
            "listening on %s without LIMITBREAK_API_KEYS: anyone who can reach this "
            "port can use the gateway", args.host,
        )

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
