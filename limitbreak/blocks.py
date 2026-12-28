"""Name the bot protection behind a refused response. For reporting only."""

from __future__ import annotations

REFUSED = {401, 403, 405, 429, 503}


def identify_protection(status: int, headers: dict, body: bytes) -> str | None:
    lowered = {k.lower(): str(v).lower() for k, v in headers.items()}
    if "x-amzn-waf-action" in lowered:  # AWS WAF also challenges with status 202
        return "aws_waf"
    if status not in REFUSED:
        return None

    server = lowered.get("server", "")
    page = body[:32768].lower()
    if "cf-mitigated" in lowered or b"_cf_chl_opt" in page or (
        "cloudflare" in server and b"just a moment" in page
    ):
        return "cloudflare"
    if "x-dd-b" in lowered or b"captcha-delivery.com" in page:
        return "datadome"
    if b"_incapsula_resource" in page or b"incapsula incident" in page:
        return "imperva"
    if server == "akamaighost":
        return "akamai"
    if b"px-captcha" in page:
        return "human"
    if any(name.startswith("x-kpsdk-") for name in lowered):
        return "kasada"
    if b"awswaf" in page:
        return "aws_waf"
    if "ddos-guard" in server or b"ddos-guard" in page:
        return "ddos_guard"
    return None
