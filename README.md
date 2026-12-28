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

A small gateway you run yourself. Put it in front of a website or API and it handles retries,
rate limiting, caching, cookies, proxies and HTML extraction, so your own code stays simple.

It does not get past every bot check. When a site refuses a request, the reply says so and
names the protection when it can.

## Quick start

```bash
git clone https://github.com/ullamua/limit-break
cd limit-break
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m limitbreak
```

```bash
curl -s http://127.0.0.1:8080/v1/fetch \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://example.com", "use_proxy": false}'
```

The dashboard is at <http://127.0.0.1:8080/dashboard>.

## Three ways to call it

### Pass-through

Put the gateway in front of a URL you already call:

```bash
curl "http://127.0.0.1:8080/proxy/https://api.github.com/repos/ullamua/limit-break"
```

Method, headers, body, query string and status code are passed on. Options go in `lb_` query
parameters, which are removed before the request leaves:

| Parameter | Effect |
|---|---|
| `lb_use_proxy=0` | connect directly |
| `lb_cache_ttl=300` | cache a successful GET for 300 seconds |
| `lb_session_id=alice` | keep cookies under this name |
| `lb_impersonate=safari17_0` | use a specific curl_cffi browser profile |
| `lb_force_solver=browser` | render with `browser` or `flaresolverr` |

Proxied replies carry `Content-Security-Policy: sandbox`, so a fetched page cannot run scripts
with access to your gateway.

### JSON fetch

`POST /v1/fetch`

```jsonc
{
  "url": "https://example.com",   // required
  "method": "GET",
  "headers": {},
  "body": null,                   // set "body_b64": true for binary
  "use_proxy": true,
  "impersonate": null,            // null picks a profile at random
  "session_id": null,
  "cache_ttl": 0,
  "timeout": 25,
  "max_retries": 5,
  "enable_solver": true,          // allow the fallback when a challenge page appears
  "force_solver": null,           // "flaresolverr" or "browser"
  "return_b64": false
}
```

The reply has `status`, `headers`, `body`, `body_b64`, `url` (after redirects), `attempts`,
`proxy`, `impersonate`, `solver`, `cached`, `ms`, `blocked_by` and `error`.

### Extract

`POST /v1/extract` takes the same fields plus `rules`:

```json
{
  "url": "https://example.com",
  "rules": {
    "title": "css:title",
    "links": "css:a::attr=href::all",
    "heading": "xpath://h1",
    "price": "regex:price: ([0-9.]+)"
  }
}
```

Add `::all` for a list, `::attr=name` for an attribute and `::html` for the markup.

## How a request is handled

1. A cached reply is returned if you asked for caching and one exists. The cache is separate
   for different headers, sessions and credentials.
2. Requests to each host are rate limited.
3. A proxy is picked from your list and the public pool. If none is left, the gateway connects
   directly (turn that off with `LIMITBREAK_DIRECT_FALLBACK=false`).
4. Failures are retried with backoff. `POST` and `PATCH` are only repeated if the request never
   left, unless you set `max_retries`. A short `Retry-After` is honoured; a long one ends the
   retries and you get the reply as it is.
5. On a challenge page, FlareSolverr or a headless browser is tried if you have set one up.
6. `blocked_by` names the protection when it is recognised: `cloudflare`, `datadome`,
   `imperva`, `akamai`, `human`, `kasada`, `aws_waf` or `ddos_guard`.

Public proxies are slow and often dead. For anything that matters, connect directly or use your
own with `LIMITBREAK_USER_PROXIES`, and never send passwords through a public proxy over plain
`http`.

## Endpoints

| Method | Path | Notes |
|---|---|---|
| `GET` | `/health` | version, proxy counts, which fallbacks are on |
| `POST` | `/v1/fetch` | fetch a URL |
| `POST` | `/v1/extract` | fetch and extract |
| `POST` | `/v1/render` | render in the headless browser |
| `ANY` | `/proxy/<url>` | pass-through |
| `POST` | `/v1/solve_captcha` | optional paid service |
| `GET` | `/v1/logs`, `/v1/summary`, `/v1/proxies/stats` | activity |
| `POST` | `/v1/admin/proxies/refresh`, `/add`, `/healthcheck` | proxy pool |
| `POST` | `/v1/admin/cache/clear` | empty the cache |
| `GET` | `/v1/admin/logs` | recent requests |
| `GET` | `/dashboard`, `/docs` | web UI and API reference |

With `LIMITBREAK_API_KEYS` set, send `X-API-Key: <key>` or `Authorization: Bearer <key>`.
Admin routes need `X-Admin-Key` and stay off until `LIMITBREAK_ADMIN_KEY` is set.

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

Token types need `sitekey` and `page_url`:

```bash
curl -s http://127.0.0.1:8080/v1/solve_captcha \
  -H 'Content-Type: application/json' \
  -d '{"type": "turnstile", "sitekey": "0x4AAA", "page_url": "https://your-site.example",
       "proxy": "http://user:pass@203.0.113.10:8080"}'
```

The reply is `{"ok": true, "provider": "...", "token": "...", "solution": {...}}`.

### Kaptra

- reCAPTCHA and Turnstile tasks need a proxy. Send `proxy` or set `LIMITBREAK_CAPTCHA_PROXY`.
  The proxy, including its password, is sent to Kaptra.
- `image` takes `image` (base64) and returns the text as `token`.
- `aws_waf_grid` takes `images` (base64 tiles) and `question` (for example `bag`) and returns
  the tile numbers in `solution.objects`.
- Optional: `action`, `cdata` (Turnstile), `enterprise` (reCAPTCHA), `invisible` (v2).
  Kaptra ignores `min_score`.

## Safety defaults

- Without API keys the gateway listens on `127.0.0.1` only and sends no CORS headers.
  Setting keys opens it on `0.0.0.0` and allows any origin, since callers must present a key.
- Private and local addresses are refused, including after redirects. To use the gateway for
  your own internal services, set `LIMITBREAK_ALLOW_PRIVATE_TARGETS=true`.
- TLS certificates are checked. `LIMITBREAK_VERIFY_TLS=false` turns that off.
- `Authorization` and `Cookie` are dropped when a redirect leads to another host.
- DNS is checked before each request, but a hostile DNS server can change its answer in
  between. Do not expose the gateway to people you do not trust on a network with secrets.

## Configuration

Environment variables, or a `.env` file. See [`.env.example`](.env.example).

| Variable (`LIMITBREAK_` prefix) | Default | Meaning |
|---|---|---|
| `HOST` | `127.0.0.1`, or `0.0.0.0` with keys | bind address |
| `PORT` | `8080` | port |
| `API_KEYS` | empty | comma separated keys |
| `ADMIN_KEY` | empty | enables admin routes |
| `CORS_ORIGINS` | none, or any with keys | comma separated origins |
| `ALLOW_PRIVATE_TARGETS` | `false` | allow local addresses |
| `VERIFY_TLS` | `true` | check certificates |
| `DB_PATH` | `./limitbreak.db` or `/data/limitbreak.db` | SQLite file |
| `LOG_RETENTION_DAYS` | `7` | how long request logs are kept |
| `ENABLE_FREE_PROXIES` | `true` | use public proxy lists |
| `USER_PROXIES` | empty | your own proxies, comma separated |
| `DIRECT_FALLBACK` | `true` | connect directly when no proxy is left |
| `MAX_CONCURRENCY` | `100` | requests in flight at once |
| `REQUEST_TIMEOUT` | `25` | seconds per attempt |
| `MAX_RETRIES` | `5` | attempts per request |
| `PER_HOST_RPS`, `PER_HOST_BURST` | `4`, `10` | rate limit per host |
| `FLARESOLVERR_URL` | empty | FlareSolverr address |
| `ENABLE_BROWSER_SOLVER` | `false` | headless browser fallback |
| `CAPTCHA_PROVIDER`, `CAPTCHA_API_KEY` | empty | paid CAPTCHA service |
| `CAPTCHA_PROXY` | empty | proxy for Kaptra tasks |
| `CAPTCHA_TIMEOUT` | `150` | seconds to wait for an answer |

For the headless browser:

```bash
pip install -r requirements-extras.txt
patchright install chromium
export LIMITBREAK_ENABLE_BROWSER_SOLVER=true
```

## Deploy

| Where | How |
|---|---|
| Docker | `docker compose up -d` (published on localhost only) |
| Docker with browser | `docker build -f Dockerfile.browser -t limitbreak-browser .` |
| Render | New, Blueprint, pick your fork. An API key is generated for you |
| Railway | `railway up`, then set `LIMITBREAK_API_KEYS` |
| Fly.io | `fly launch --copy-config --no-deploy`, create the volume, `fly deploy` |
| Koyeb | uses `koyeb.yaml`, set `LIMITBREAK_API_KEYS` |
| Heroku style | `Procfile` and `app.json` |
| Vercel | not recommended: no lasting storage and short timeouts |

For FlareSolverr next to Docker:

```bash
LIMITBREAK_FLARESOLVERR_URL=http://flaresolverr:8191 docker compose --profile solver up -d
```

On a server of your own:

```bash
sudo useradd -r -s /usr/sbin/nologin limitbreak
sudo git clone https://github.com/ullamua/limit-break /opt/limit-break
sudo python3 -m venv /opt/limit-break/.venv
sudo /opt/limit-break/.venv/bin/pip install -r /opt/limit-break/requirements.txt
sudo mkdir -p /var/lib/limitbreak && sudo chown limitbreak: /var/lib/limitbreak
sudo cp /opt/limit-break/deploy/systemd/limitbreak.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now limitbreak
```

Put settings in `/etc/limitbreak.env`. Reverse proxy examples are in `deploy/nginx` and
`deploy/caddy`.

## Upgrading from 1.0

- Without API keys, other machines can no longer reach the gateway and browser pages on other
  origins can no longer call it.
- Local and private addresses are refused unless you allow them.
- The `changeme-admin` default is gone. Set `LIMITBREAK_ADMIN_KEY` to use admin routes.
- Certificates are now checked.
- `POST` and `PATCH` are no longer retried automatically after they were sent.

## Development

```bash
pip install -r requirements-dev.txt
ruff check .
pytest
```

The tests run against a local stand-in site and need no network.

## Responsible use

Use it on your own systems, or where the site's terms and the owner allow automated access.
A refusal is an answer: respect it.

## License

[MIT](LICENSE)
