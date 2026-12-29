<pre style="font-family: monospace; white-space: pre;">
888 d8b               d8b 888         888                               888
888 Y8P               Y8P 888         888                               888
888                       888         888                               888
888 888 88888b.d88b.  888 888888      88888b.  888d888 .d88b.   8888b.  888  888
888 888 888 "888 "88b 888 888         888 "88b 888P"  d8P  Y8b     "88b 888 .88P
888 888 888  888  888 888 888  888888 888  888 888    88888888 .d888888 888888K
888 888 888  888  888 888 Y88b.       888 d88P 888    Y8b.     888  888 888 "88b
888 888 888  888  888 888  "Y888      88888P"  888     "Y8888  "Y888888 888  888
</pre>

A gateway you run yourself. Put it in front of a website or API and it takes care of retries,
rate limits, caching, cookies, proxies, rendering and extraction, so your own code stays small.

It does not get past every bot check, and it does not try to beat CAPTCHAs on its own. When a
site refuses a request, the reply says so, names the protection when it can, and can hand the
check to you.

## Quick start

```bash
git clone https://github.com/ullamua/limit-break
cd limit-break
python -m venv .venv && . .venv/bin/activate
pip install .
limitbreak
```

```bash
curl -s http://127.0.0.1:8080/v1/fetch \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://example.com"}'
```

The dashboard is at <http://127.0.0.1:8080/dashboard>, the API reference at
<http://127.0.0.1:8080/docs>. Run `limitbreak doctor` if something looks off.

Optional parts:

| Install | Adds |
|---|---|
| `pip install ".[browser]"` then `patchright install chromium` | rendering and the check window |
| `pip install ".[documents]"` | PDFs, images and OCR (OCR also needs `tesseract`) |
| `pip install ".[transcribe]"` | audio and video transcripts (also needs `ffmpeg`) |
| `pip install ".[postgres,redis]"` | several gateway processes sharing one state |

## What it does

- **Fetch** with browser-like TLS profiles, sane retries, `Retry-After`, caching and size limits
- **Extract** with CSS, XPath and regex rules, or **inspect** a page, feed, sitemap, JSON, CSV or
  PDF and get one tidy document back
- **Render** JavaScript pages in an isolated browser, with screenshots and console logs
- **Proxies** in trust tiers, scored per site, with `direct`, `strict`, `pinned` and `failover`
  routes
- **Sessions** that keep cookies, profile and route together, encrypted on disk
- **Jobs**, batches, schedules, signed webhooks and live events
- **Dashboard**, Prometheus metrics, request traces and redacted logs

## Using it

### From the shell

```bash
limitbreak fetch https://example.com
limitbreak extract https://example.com -r title=css:h1
limitbreak inspect https://news.ycombinator.com/rss
```

### From Python or JavaScript

```python
from limitbreak_client import LimitBreak   # pip install ./sdk/python

gateway = LimitBreak("http://127.0.0.1:8080", api_key=None)
page = gateway.extract("https://example.com", {"title": "css:h1"})
print(page["data"]["title"])
```

```js
import { LimitBreak } from "./sdk/js/limitbreak.js";

const gateway = new LimitBreak({ url: "http://127.0.0.1:8080" });
const page = await gateway.extract("https://example.com", { title: "css:h1" });
console.log(page.data.title);
```

### As a pass-through

```bash
curl "http://127.0.0.1:8080/proxy/https://api.github.com/repos/ullamua/limit-break"
```

Method, headers, body and status code are passed on. Options go in `lb_` query parameters,
which are removed before the request leaves: `lb_session_id`, `lb_cache_ttl`, `lb_route`,
`lb_region`, `lb_use_proxy=0`, `lb_impersonate` and `lb_force_solver`. Replies carry
`Content-Security-Policy: sandbox`, so a fetched page cannot run scripts against your gateway.

### Main endpoints

| Method | Path | Does |
|---|---|---|
| `POST` | `/v1/fetch`, `/v1/extract`, `/v1/inspect`, `/v1/render` | one URL |
| `POST` | `/v1/batch`, `/v1/jobs`, `/v1/schedules` | many URLs, now, later or repeatedly |
| `ANY` | `/proxy/<url>` | pass-through |
| `GET` | `/v1/traces/{id}`, `/v1/logs`, `/v1/summary`, `/v1/metrics`, `/v1/events` | what happened |
| `GET` | `/v1/sessions`, `/v1/profiles`, `/v1/handoffs`, `/v1/domains` | stored state |
| `POST` | `/v1/solve_captcha` | optional paid service |

The full contract is in [`docs/openapi.json`](docs/openapi.json).

## Reading a reply

`status` is what the site answered. `outcome` says what that means: `ok`, `challenge_required`,
`access_denied`, `rate_limited`, `http_error`, `server_error`, `timeout`, `network_error`,
`no_usable_proxy`, `too_large`, `invalid_response`, `circuit_open` or `cancelled`. Every reply
has a `trace_id` you can look up to see each attempt.

A refusal is not retried from another address. A guessed vendor in `blocked_by` comes with a
confidence and the evidence in `detection`.

## When a site wants a person

On your own desktop, limit-break can open a browser window, wait while you pass the check, and
keep the session:

```bash
limitbreak solve https://example.com/members --session me
limitbreak solve https://example.com/login --session me --keep-open   # to log in
limitbreak fetch https://example.com/members --session me
```

Set `LIMITBREAK_HANDOFF_WINDOW=true` and the window also opens by itself when an API call meets
a challenge page. It needs the `browser` extra and a graphical session, so leave it off on
servers. There, the request ends as `challenge_required` and is listed under `/v1/handoffs`.

limit-break never clicks the widget for you. Some sites refuse an automated browser even when a
real person clicks, and some tie their cookie to the browser that earned it, so a later plain
fetch may be asked again.

## CAPTCHA services (optional, paid)

Off by default. With your own account the gateway forwards a task to the provider and returns
the answer. It does not fill the answer into any page. Use it only where you have permission.

```bash
export LIMITBREAK_CAPTCHA_PROVIDER=kaptra
export LIMITBREAK_CAPTCHA_API_KEY=your_key
```

| Provider | `type` values |
|---|---|
| `2captcha` | `recaptcha_v2`, `recaptcha_v3`, `hcaptcha`, `turnstile` |
| `capsolver` | `recaptcha_v2`, `recaptcha_v3`, `hcaptcha`, `turnstile` |
| `anticaptcha` | `recaptcha_v2`, `recaptcha_v3`, `hcaptcha`, `turnstile` |
| `kaptra` | `recaptcha_v2`, `recaptcha_v3`, `turnstile`, `image`, `aws_waf_grid` |

```bash
curl -s http://127.0.0.1:8080/v1/solve_captcha \
  -H 'Content-Type: application/json' \
  -d '{"type": "turnstile", "sitekey": "0x4AAA", "page_url": "https://your-site.example",
       "proxy": "http://user:pass@203.0.113.10:8080"}'
```

### Kaptra

- reCAPTCHA and Turnstile tasks need a proxy. Send `proxy` or set `LIMITBREAK_CAPTCHA_PROXY`.
  The proxy, including its password, is sent to Kaptra.
- `image` takes `image` (base64) and returns the text as `token`.
- `aws_waf_grid` takes `images` (base64 tiles) and `question` (for example `bag`) and returns
  the tile numbers in `solution.objects`.
- Optional: `action`, `cdata` (Turnstile), `enterprise` (reCAPTCHA), `invisible` (v2).
  Kaptra ignores `min_score`.

## Proxies

```bash
export LIMITBREAK_USER_PROXIES=http://user:pass@203.0.113.10:8080,socks5://203.0.113.11:1080
```

| `route` | Behaviour |
|---|---|
| `auto` | best proxy you have, direct connection as the last resort |
| `direct` | no proxy |
| `strict` | a proxy or nothing, never your own address |
| `pinned` | the same way out for the whole session |
| `failover` | direct first, a proxy only after a connection failure |

The public proxy pool is off unless you set `LIMITBREAK_ENABLE_FREE_PROXIES=true`. Even then it
only carries plain reads: never credentials, sessions or anything you send.

## Safety

- Without API keys it listens on this machine only, and refuses to listen anywhere else.
- Private and local addresses are refused, including after redirects and inside the browser.
  The connection goes to the address that was checked, so DNS rebinding does not slip through.
- TLS is verified, replies have a size limit, secrets in URLs are masked before logging.
- Sessions, jobs and logs are separate for every API key.

More in [docs/security.md](docs/security.md).

## Docs

- [Configuration](docs/configuration.md)
- [Deployment](docs/deployment.md)
- [Upgrading from 1.x](docs/upgrading.md)
- [Plugins](docs/plugins.md)
- [Security and threat model](docs/security.md)
- [Benchmarks](docs/benchmarks.md)
- [Changelog](CHANGELOG.md)

## Development

```bash
pip install -r requirements-dev.txt
ruff check .
pytest
```

Tests use a local stand-in site and need no network. The browser tests are skipped without the
`browser` extra; the window tests also need a display (`xvfb-run -a pytest` works).

## Responsible use

Use it on your own systems, or where the site's terms and the owner allow automated access.
A refusal is an answer: respect it.

## License

[MIT](LICENSE)
