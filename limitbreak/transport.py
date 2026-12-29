"""One attempt on the wire: pinned addresses, checked redirects and a size limit."""

from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from .config import settings
from .guard import BlockedTarget, check_target, is_public_ip, tidy_url

REDIRECT_STATUS = {301, 302, 303, 307, 308}
SENSITIVE_HEADERS = {"authorization", "cookie", "proxy-authorization", "x-api-key", "api-key",
                     "x-auth-token"}
MAX_REDIRECTS = 10
ABORT_TRANSFER = 0xFFFFFFFF


class TooLarge(RuntimeError):
    pass


class TooManyRedirects(RuntimeError):
    pass


@dataclass
class Reply:
    status: int
    header_list: list[tuple[str, str]]
    body: bytes
    url: str
    cookies: list[dict]


def _cookie_pairs(value: str) -> list[tuple[str, str]]:
    pairs = (chunk.split("=", 1) for chunk in value.split(";") if "=" in chunk)
    return [(name.strip(), content.strip()) for name, content in pairs if name.strip()]


def _origin(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return parts.scheme.lower(), parts.hostname or ""


def _export(jar, sent: list[dict]) -> list[dict]:
    expiry = {(c["name"], c["domain"], c["path"]): c.get("expires") for c in sent}
    return [
        {"name": c.name, "value": c.value or "", "domain": c.domain.lower(), "path": c.path,
         "secure": bool(c.secure),
         "expires": c.expires or expiry.get((c.name, c.domain.lower(), c.path))}
        for c in jar
    ]


def send(method: str, url: str, headers: dict, body: bytes | None, cookies: list[dict],
         *, profile: str, timeout: float, proxy: str | None = None,
         max_bytes: int | None = None, follow: bool | None = None) -> Reply:
    """Blocking. Follows redirects itself so that every hop is checked."""
    from curl_cffi import CurlOpt
    from curl_cffi import requests as cc_requests

    limit = max_bytes or settings.max_response_bytes
    follow = settings.follow_redirects if follow is None else follow
    deadline = time.monotonic() + timeout
    headers = dict(headers)
    extra: list[tuple[str, str]] = []
    for name in [h for h in headers if h.lower() == "cookie"]:
        extra += _cookie_pairs(headers.pop(name))

    with cc_requests.Session() as session:
        for cookie in cookies:
            session.cookies.set(cookie["name"], cookie["value"], domain=cookie["domain"],
                                path=cookie["path"], secure=cookie["secure"])
        # Cookies given by the caller belong to the first host only.
        for name, value in extra:
            session.cookies.set(name, value, domain=_origin(url)[1])
        sent = cookies + [{"name": n, "value": v, "domain": _origin(url)[1], "path": "/"}
                          for n, v in extra]

        for _ in range(MAX_REDIRECTS + 1):
            target = check_target(url)
            options = {}
            if target.pin:
                options[CurlOpt.RESOLVE] = [target.pin]
            if not proxy:
                options[CurlOpt.PROXY] = ""  # ignore proxy variables from the environment
            session.curl_options = options
            received = bytearray()
            overflow = False

            def collect(chunk: bytes) -> int:
                nonlocal overflow
                if len(received) + len(chunk) > limit:  # noqa: B023
                    overflow = True
                    return ABORT_TRANSFER
                received.extend(chunk)  # noqa: B023
                return len(chunk)

            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("request deadline passed")
            try:
                response = session.request(
                    method, url, headers=headers, data=body, allow_redirects=False,
                    impersonate=profile, timeout=left, verify=settings.verify_tls,
                    proxies={"http": proxy, "https": proxy} if proxy else None,
                    content_callback=collect,
                )
            except Exception as error:
                if overflow:
                    raise TooLarge(f"response is larger than {limit} bytes") from error
                raise

            address = getattr(response, "primary_ip", "")
            if (not proxy and address and not settings.allow_private_targets
                    and not is_public_ip(address)):
                raise BlockedTarget(f"{target.host} connected to a private address")

            location = response.headers.get("location")
            status = response.status_code
            if not (follow and status in REDIRECT_STATUS and location):
                return Reply(status, list(response.headers.multi_items()), bytes(received), url,
                             _export(session.cookies.jar, sent))

            following = tidy_url(urljoin(url, location))
            if method != "HEAD" and (status == 303 or (status in (301, 302) and method == "POST")):
                method, body = "GET", None
                headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
            before, after = _origin(url), _origin(following)
            if before[1] != after[1] or (before[0] == "https" and after[0] == "http"):
                headers = {k: v for k, v in headers.items() if k.lower() not in SENSITIVE_HEADERS}
            url = following

    raise TooManyRedirects(f"more than {MAX_REDIRECTS} redirects")
