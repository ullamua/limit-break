"""A loopback proxy that all browser traffic goes through.

A browser resolves names and follows redirects by itself, so checking URLs inside the
page is not enough. Here every connection is checked and pinned before it is opened.
"""

from __future__ import annotations

import asyncio
import base64
from urllib.parse import unquote, urlsplit

from ..config import settings
from ..guard import BlockedTarget, check_target

HEAD_LIMIT = 64 * 1024


async def _relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()


class EgressProxy:
    def __init__(self, upstream: str | None = None) -> None:
        self.upstream = urlsplit(upstream) if upstream else None
        self.blocked: list[str] = []
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def __aenter__(self) -> EgressProxy:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc) -> None:
        self._server.close()
        for writer in list(self._writers):
            writer.close()
        await self._server.wait_closed()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    def _auth_line(self) -> bytes:
        if not self.upstream or not self.upstream.username:
            return b""
        pair = f"{unquote(self.upstream.username)}:{unquote(self.upstream.password or '')}"
        return b"Proxy-Authorization: Basic " + base64.b64encode(pair.encode()) + b"\r\n"

    async def _connect(self, url: str):
        """Open a connection for url, or raise BlockedTarget."""
        target = await asyncio.to_thread(check_target, url)
        if self.upstream:
            return target, await asyncio.open_connection(self.upstream.hostname,
                                                         self.upstream.port)
        address = target.addresses[0] if target.addresses else target.host
        last: OSError | None = None
        for address in target.addresses or (target.host,):
            try:
                return target, await asyncio.open_connection(address, target.port)
            except OSError as error:
                last = error
        raise last or OSError(f"could not connect to {address}")

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        remote = None
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
            if len(head) > HEAD_LIMIT:
                return
            first, _, rest = head.partition(b"\r\n")
            method, address, version = first.decode("latin-1").split(" ", 2)
            tunnel = method.upper() == "CONNECT"
            url = f"https://{address}/" if tunnel else address
            try:
                target, (remote_reader, remote) = await self._connect(url)
            except BlockedTarget:
                self.blocked.append(url.split("?", 1)[0])
                writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                return

            if tunnel:
                if self.upstream:
                    remote.write(f"CONNECT {address} HTTP/1.1\r\nHost: {address}\r\n".encode()
                                 + self._auth_line() + b"\r\n")
                    reply = await asyncio.wait_for(remote_reader.readuntil(b"\r\n\r\n"), 30)
                    if reply.split(b" ", 2)[1] != b"200":
                        writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                        return
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
            else:
                # One request per connection, so it cannot be reused for an unchecked host.
                if not self.upstream:
                    parts = urlsplit(target.url)
                    address = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                kept = [line for line in rest.split(b"\r\n")
                        if line and not line.lower().startswith(
                            (b"connection:", b"proxy-", b"keep-alive:"))]
                upgrade = any(line.lower().startswith(b"upgrade:") for line in kept)
                kept.append(b"Connection: Upgrade" if upgrade else b"Connection: close")
                remote.write(f"{method} {address} {version}\r\n".encode("latin-1")
                             + b"\r\n".join(kept) + b"\r\n" + self._auth_line() + b"\r\n")
            await remote.drain()
            await asyncio.gather(_relay(reader, remote), _relay(remote_reader, writer))
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
                ValueError, IndexError, OSError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()
            if remote:
                remote.close()


def upstream_for(proxy: str | None) -> str | None:
    if proxy and urlsplit(proxy).scheme != "http":
        raise RuntimeError("the browser can only route through http proxies")
    return proxy


def chromium_args() -> list[str]:
    # Without this, Chromium skips the proxy for loopback addresses.
    args = ["--proxy-bypass-list=<-loopback>",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic"]
    if not settings.verify_tls:
        args.append("--ignore-certificate-errors")
    return args
