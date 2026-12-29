"""Classify refusals and challenges. Used for reporting and to decide when to stop."""

from __future__ import annotations

from dataclasses import asdict, dataclass

REFUSED = {401, 403, 405, 429, 451, 503}
CHALLENGE_STATUS = {202, 403, 405, 429, 503, 520, 521, 522, 523, 524, 525, 526, 527}


@dataclass
class Detection:
    family: str
    vendor: str | None
    confidence: float
    evidence: list[str]
    snippet: str = ""

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def is_challenge(self) -> bool:
        return self.family in ("js_challenge", "interactive_challenge")


# (vendor, family, where to look, marker, confidence)
SIGNATURES = [
    ("aws_waf", "js_challenge", "header", "x-amzn-waf-action", 0.95),
    ("cloudflare", "js_challenge", "header", "cf-mitigated", 0.95),
    ("cloudflare", "js_challenge", "body", b"_cf_chl_opt", 0.9),
    ("cloudflare", "js_challenge", "body", b"challenge-platform", 0.7),
    ("datadome", "interactive_challenge", "header", "x-dd-b", 0.85),
    ("datadome", "interactive_challenge", "body", b"captcha-delivery.com", 0.9),
    ("imperva", "access_denied", "body", b"_incapsula_resource", 0.85),
    ("imperva", "access_denied", "body", b"incapsula incident", 0.9),
    ("akamai", "access_denied", "server", "akamaighost", 0.7),
    ("human", "interactive_challenge", "body", b"px-captcha", 0.9),
    ("kasada", "js_challenge", "header", "x-kpsdk-", 0.85),
    ("aws_waf", "js_challenge", "body", b"awswaf", 0.7),
    ("ddos_guard", "js_challenge", "server", "ddos-guard", 0.75),
    ("ddos_guard", "js_challenge", "body", b"ddos-guard", 0.6),
    ("cloudflare", "js_challenge", "body", b"just a moment...", 0.75),
]

GENERIC_CHALLENGE = (
    b"please verify you are a human",
    b"checking your browser before accessing",
    b"<title>attention required",
    b"g-recaptcha",
    b"h-captcha",
    b"cf-turnstile",
)
GEO_MARKERS = (b"not available in your country", b"not available in your region",
               b"unavailable in your location")


def _snippet(page: bytes, marker: bytes) -> str:
    at = max(0, page.find(marker))
    text = page[max(0, at - 40):at + 120].decode("utf-8", "replace")
    return " ".join(text.split())


def classify(status: int, headers: dict, body: bytes) -> Detection | None:
    """None when the reply is not a refusal. A vendor name is a guess with a confidence."""
    lowered = {k.lower(): str(v).lower() for k, v in headers.items()}
    page = body[:65536].lower()
    waf_action = "x-amzn-waf-action" in lowered  # AWS WAF also challenges with status 202
    if status not in CHALLENGE_STATUS | REFUSED and not waf_action:
        return None
    if status == 202 and not waf_action:
        return None

    if status == 401:
        evidence = ["status 401"]
        if "www-authenticate" in lowered:
            evidence.append("www-authenticate header")
        return Detection("authentication", None, 0.95 if len(evidence) > 1 else 0.7, evidence)
    if status == 451:
        return Detection("geo_restriction", None, 0.9, ["status 451"])

    server = lowered.get("server", "")
    for vendor, family, where, marker, confidence in SIGNATURES:
        if where == "header":
            found = any(name.startswith(marker) for name in lowered)
            label = f"header {marker}"
        elif where == "server":
            found, label = marker in server, f"server: {marker}"
        else:
            found, label = marker in page, f"body marker {marker.decode()!r}"
        if not found:
            continue
        if vendor == "cloudflare" and marker == b"just a moment..." and "cloudflare" not in server:
            continue
        snippet = _snippet(page, marker) if where == "body" else ""
        if status == 429 and where != "header":
            break
        return Detection(family, vendor, confidence, [f"status {status}", label], snippet)

    if status == 429:
        return Detection("rate_limit", None, 0.9, ["status 429"])
    if status in (403, 405, 503):
        for marker in GEO_MARKERS:
            if marker in page:
                return Detection("geo_restriction", None, 0.6,
                                 [f"status {status}", "region wording"], _snippet(page, marker))
        for marker in GENERIC_CHALLENGE:
            if marker in page:
                return Detection("interactive_challenge", None, 0.5,
                                 [f"status {status}", f"body marker {marker.decode()!r}"],
                                 _snippet(page, marker))
        if "cloudflare" in server and status in (403, 503) and b"<html" in page:
            return Detection("access_denied_or_challenge", "cloudflare", 0.4,
                             [f"status {status}", "server: cloudflare"])
        if status == 403:
            return Detection("access_denied_or_challenge", None, 0.3, ["status 403"])
    return None
