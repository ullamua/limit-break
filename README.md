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

> **Self-hosted scraping & API gateway with browser TLS impersonation, smart proxy rotation, automatic challenge solving, sticky sessions, and a built-in dashboard. Free, unlimited, drop-in.**

`limit-break` sits in front of any HTTP API or website you want to scrape and turns brittle requests into reliable ones. You point your code at `http://your-gateway/...` and limit-break handles the hard stuff: rotating IPs, mimicking real browsers at the TLS-fingerprint level, retrying on failures, persisting login cookies, caching, and falling back to a real browser only when nothing else works.

There are no paid services in the default setup. No API keys to buy. No subscriptions. You can run it on a $5 VPS, on your laptop, or for free on Render / Railway / Fly / Koyeb.

```
                ┌──────────────────── limit-break ───────────────────┐
your code ─►    │  rate-limit ─► impersonate ─► proxy pool ─► retry  │ ─► upstream
                │       └─ on challenge ─► FlareSolverr ─► browser ─┘│
                └────────────────────────────────────────────────────┘
```

## Why people use it

| Pain | What limit-break does |
|---|---|
| `403 Forbidden` even with a "real" User-Agent | Real browser TLS/JA3/HTTP-2 fingerprints via `curl_cffi` (Chrome, Firefox, Safari, Edge, mobile Safari) |
| One IP gets banned, retry from another | Built-in pool of free public proxies (16 sources, auto-refreshed) plus your own private list |
| Cloudflare interstitial / "Just a moment…" | Auto-detects and falls back to FlareSolverr → headless browser solver |
| Login flows break across requests | Per-host sticky sessions persist cookies in SQLite, including `cf_clearance` |
| Same call repeated 100×/hour | Pluggable response cache (`cache_ttl` per request) |
| Need structured data, not raw HTML | `/v1/extract` with CSS, XPath, or regex rules |
| You want to drop it in front of an existing client | Transparent `/proxy/<url>` mode — no JSON wrapping, full pass-through |
| You want to *see* what's happening | Built-in `/dashboard` with live request log, success rates, and proxy health |

## Quickstart (60 seconds)

```bash
git clone https://github.com/limit-break/limit-break
cd limit-break
pip install -r requirements.txt selectolax lxml
python -m limitbreak                 # listens on :8080
```

In another terminal:

```bash
curl -s -X POST http://127.0.0.1:8080/v1/fetch \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://httpbin.org/headers"}' | head -c 400
```

Open the dashboard: <http://127.0.0.1:8080/dashboard>

## Drop-in mode (no code changes)

Already have a scraper or HTTP client? Just point its base URL through limit-break:

```bash
# instead of: curl https://api.example.com/v1/things
curl http://127.0.0.1:8080/proxy/https://api.example.com/v1/things
```

`POST`, custom headers, request body, query string, status code, response headers — all pass through verbatim. Add `?lb_use_proxy=0` to disable IP rotation for that one call, `?lb_session_id=alice` for sticky cookies, `?lb_cache_ttl=300` for caching, etc.

## Use it on any API in 30 seconds

The whole gateway is one URL prefix. **Take any URL your code already calls and stick `http://your-limit-break-host/proxy/` in front of it.** That's it.

```text
BEFORE:  https://api.example.com/v1/things?page=2
AFTER :  http://your-limit-break-host/proxy/https://api.example.com/v1/things?page=2
                ────── this part is limit-break ──────  └──── your original URL, untouched ────┘
```

Method, headers, request body, query string, status code, response headers, redirects — all pass through verbatim. You don't change a single line of business logic.

### Three real examples

**1. JavaScript / Node — wrap `fetch`**
```js
const GW = "http://localhost:8080/proxy/";
const lbFetch = (url, opts) => fetch(GW + url, opts);

// from now on, replace fetch(...) with lbFetch(...) everywhere.
const r = await lbFetch("https://api.github.com/repos/torvalds/linux");
```

**2. Python — wrap `requests`**
```python
import requests
GW = "http://localhost:8080/proxy/"

def get(url, **kw):  return requests.get(GW + url, **kw)
def post(url, **kw): return requests.post(GW + url, **kw)

r = get("https://api.github.com/repos/torvalds/linux")
```

**3. curl, Go, Ruby, PHP, anything else** — just prepend the prefix. There is no SDK; there doesn't need to be.

### Tune any one call without changing your code

Append `lb_*` query params and limit-break peels them off before forwarding:

| Add to the URL | What it does |
|---|---|
| `?lb_cache_ttl=300` | cache the response for 5 minutes |
| `?lb_use_proxy=0` | skip the proxy pool — use for your own internal APIs |
| `?lb_session_id=alice` | persist cookies across calls per "alice" |
| `?lb_impersonate=safari17_0` | force a specific browser TLS fingerprint |
| `?lb_force_solver=browser` | jump straight to the headless browser solver |

### When to use which mode

| Your situation | Recommended setup |
|---|---|
| **Your own internal API** (no anti-bot) | `/proxy/...?lb_use_proxy=0&lb_cache_ttl=N` — basically a smart cache + retry layer |
| **Public API with rate limits** (GitHub, Reddit, etc.) | default `/proxy/...?lb_cache_ttl=60` — proxy rotation spreads load |
| **Site behind Cloudflare / DataDome** | default `/proxy/...` — auto-falls back to FlareSolverr/browser solver on challenge |
| **Scraping HTML for structured data** | use `POST /v1/extract` with CSS/XPath rules instead of `/proxy/` |
| **Streaming video / WebSockets** | **don't** put limit-break in front of these — use it for the metadata calls only |

### What it costs you (latency)

Honest numbers from real measurements against live upstreams:

| Scenario | Added latency from limit-break |
|---|---|
| **Cached response** (you set `cache_ttl > 0`) | **~3–8 ms** — the request never even leaves the box |
| **Direct mode** (`use_proxy=false`) — what you'd use for clean APIs | **~10–20 ms** of overhead on top of the upstream's own latency |
| **Through the free proxy pool** | **~80–300 ms** added (it's the public IPs that are slow, not the gateway) |
| **Forced browser solver fallback** | **2–6 seconds** — but only fires when the site actually challenges you |

For most APIs the overhead is invisible — and once you turn on `cache_ttl`, repeat calls become *faster* than what you had before.

## API

All endpoints are JSON unless noted. If `LIMITBREAK_API_KEYS` is set, supply `X-API-Key: <key>` (or `Authorization: Bearer <key>`).

### `POST /v1/fetch`

The everything-endpoint. Returns the upstream response plus metadata.

```jsonc
{
  "url":         "https://example.com/api",      // required
  "method":      "GET",                           // any HTTP verb
  "headers":     {"X-Custom": "1"},               // optional
  "body":        "raw string or base64",          // optional
  "use_proxy":   true,                            // false = direct
  "impersonate": null,                            // e.g. "chrome131" — null = random
  "session_id":  "alice",                         // sticky cookies per host
  "cache_ttl":   60,                              // seconds; 0 = off
  "force_solver": null,                           // "flaresolverr" | "browser"
  "max_retries": 5,
  "timeout":     30
}
```

Response:
```jsonc
{
  "status": 200, "headers": {...}, "body": "...",
  "url": "https://example.com/api",   // after redirects
  "proxy": "http://1.2.3.4:8080",     // null if direct
  "impersonate": "chrome131",
  "solver": null,                     // "flaresolverr" / "browser" if used
  "cached": false, "ms": 412.7,
  "attempts": 1
}
```

### `POST /v1/extract`

Same body as `/v1/fetch`, plus a `rules` map. Each rule value is one of:

- `css:h1.title`              — first match
- `css:a::attr=href::all`     — list of attribute values
- `xpath://meta[@name='description']/@content`
- `regex:price:\s*\$([0-9.]+)`

```bash
curl -s -X POST http://127.0.0.1:8080/v1/extract -H 'Content-Type: application/json' -d '{
  "url": "https://news.ycombinator.com",
  "rules": {
    "titles": "css:.titleline > a::text::all",
    "links":  "css:.titleline > a::attr=href::all"
  }
}'
```

### `GET /proxy/<absolute-url>`

Transparent pass-through. Anything you can do with the upstream you can do here. Special `lb_*` query params pop out and tune the gateway:

| Param | Effect |
|---|---|
| `lb_use_proxy=0` | disable IP rotation |
| `lb_session_id=alice` | sticky cookies per host |
| `lb_impersonate=safari17_0` | force a specific TLS fingerprint |
| `lb_cache_ttl=120` | cache for N seconds |
| `lb_force_solver=browser` | jump straight to the browser |

### Other endpoints

| Method | Path | Notes |
|---|---|---|
| `GET`  | `/health` | liveness + version + solver status |
| `GET`  | `/v1/logs?limit=100&host=...` | recent requests |
| `GET`  | `/v1/summary?window=300` | success rate, avg latency, cache hits |
| `POST` | `/v1/render` | force browser-rendered fetch |
| `POST` | `/v1/solve_captcha` | optional paid solver passthrough (off unless configured) |
| `POST` | `/v1/admin/proxies/refresh` | re-pull free proxy lists |
| `POST` | `/v1/admin/proxies/add` | inject your own (admin key) |
| `POST` | `/v1/admin/cache/clear` | flush response cache |
| `GET`  | `/dashboard` | live HTML dashboard |

Admin endpoints require `X-Admin-Key: $LIMITBREAK_ADMIN_KEY`.

## How it actually beats anti-bot

1. **Real browser TLS/JA3 fingerprints.** We use [`curl_cffi`](https://github.com/lexiforest/curl_cffi) which links libcurl-impersonate, so the TLS handshake is byte-identical to Chrome/Firefox/Safari. Stock `requests` / `httpx` / `aiohttp` cannot do this.
2. **Per-call profile rotation.** Every request randomly picks from ~15 modern browser fingerprints (`chrome131`, `safari17_2_ios`, `firefox133`, `edge101`, …). You can pin one with `impersonate`.
3. **Per-host token-bucket rate limiting.** Configurable RPS + burst per upstream so you don't trip rate limits.
4. **Smart proxy pool.** 16 free public lists are merged, deduped, and validated. Bad proxies get cooled-down (60 s for challenges, 30 s for transient errors). Healthy ones are recycled. Add your own private list at any time.
5. **Sticky sessions.** When you pass `session_id`, cookies are stored in SQLite per `(session_id, host)`. The next request with the same `session_id` re-attaches them — including `cf_clearance` for hosts behind Cloudflare.
6. **Challenge fallback chain.** If the response looks like a challenge page (HTTP 403/503 + Cloudflare/DataDome/PerimeterX/Akamai signature), limit-break automatically:
   - tries [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) if `LIMITBREAK_FLARESOLVERR_URL` is set,
   - then a real headless browser via [Patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright) (preferred — patches Playwright leak vectors) or vanilla Playwright,
   - polls the page for up to `LIMITBREAK_BROWSER_SOLVER_TIMEOUT` seconds while the JS challenge runs, clicks any visible Turnstile checkbox, then captures the post-challenge HTML and re-uses `cf_clearance` for subsequent same-host requests so you don't pay the browser cost every time.
7. **Pluggable cache.** SQLite-backed, keyed on (method, url, body). Set `cache_ttl` per call. Great for development.

### Honest expectations — what we measured

We tested a fresh limit-break running on a public datacenter IP against real targets. **Datacenter IPs are the worst case for anti-bot scoring.** Numbers from a residential IP or with private proxies will be substantially better.

| Target | Protection | TLS-impersonate alone | + Patchright headless | Notes |
|---|---|---|---|---|
| `api.github.com/...` | none | **200 in ~50 ms** | n/a | trivially works |
| `discord.com/api/v9/gateway` | CF (light) | **200 in ~70 ms** | n/a | TLS fingerprint is enough |
| `cloudflare.com/cdn-cgi/trace` | CF own | **200 in ~60 ms** | n/a | works |
| `nowsecure.nl` | CF demo | **200 in ~600 ms** | n/a | works |
| `patreon.com` | CF "Under Attack" | 403 challenge | 403 challenge | even Patchright fails from a flagged IP |
| `g2.com` | DataDome (max) | 403 challenge | 403 challenge | DataDome blocks GCP/AWS IPs aggressively |
| `zillow.com` | PerimeterX | 403 challenge | 403 challenge | hard target |

**The honest truth about the scraping arms race:**

- For public APIs and "normal" sites, TLS impersonation alone wins almost every time.
- For sites behind **Cloudflare's "I'm Under Attack" mode** or **DataDome at maximum sensitivity**, *no* free, fully-automated solver running on a datacenter IP will beat them in 2026. That includes our solver, FlareSolverr, plain Playwright, undetected-chromedriver, and all open-source competitors. The detection is too good.
- The two things that consistently move the success rate from ~10% to 70-90% on those hard targets are **(a) residential IPs** (BYO via `LIMITBREAK_EXTRA_PROXIES`) and **(b) a paid CAPTCHA service** (see below). limit-break supports both, but neither is something we can ship for free.
- We will not promise you 100% on Cloudflare "I'm Under Attack" or DataDome. Anyone who does is lying.

### Optional paid CAPTCHA solver (off by default, BYO key)

For sites that drop you into an interactive image CAPTCHA (reCAPTCHA v2/v3, hCaptcha, Cloudflare Turnstile in interactive mode), no free solver works. limit-break can call out to one of these third-party services if you have an account:

| Provider | Set `LIMITBREAK_CAPTCHA_PROVIDER=` | Roughly |
|---|---|---|
| [2captcha](https://2captcha.com) | `2captcha` | $1–3 / 1k solves |
| [CapSolver](https://capsolver.com) | `capsolver` | $0.8–2 / 1k solves |
| [Anti-Captcha](https://anti-captcha.com) | `anticaptcha` | $1–2 / 1k solves |

```bash
export LIMITBREAK_CAPTCHA_PROVIDER=2captcha
export LIMITBREAK_CAPTCHA_API_KEY=your_key_here
```

Then either let the gateway use it automatically, or call it directly:

```bash
curl -s -X POST http://127.0.0.1:8080/v1/solve_captcha \
  -H 'Content-Type: application/json' \
  -d '{"type":"turnstile","sitekey":"0x4AAA...","page_url":"https://target.example/"}'
# → {"ok":true,"token":"03AGdBq2...","provider":"2captcha"}
```

This is the **only** part of limit-break that costs money, it is **off** unless you opt in, and you bring your own key — limit-break never bills you.

## Configuration

Everything is env-vars. Prefix `LIMITBREAK_`. See `.env.example` for the full list.

| Var | Default | Notes |
|---|---|---|
| `LIMITBREAK_PORT` | `8080` | listen port (also overridable via `--port`) |
| `LIMITBREAK_HOST` | `0.0.0.0` | bind address |
| `LIMITBREAK_DB_PATH` | `./limitbreak.db` | SQLite path; on Render/Fly use `/data/...` |
| `LIMITBREAK_API_KEYS` | _empty = open_ | comma-separated bearer keys |
| `LIMITBREAK_ADMIN_KEY` | `changeme-admin` | required for admin endpoints |
| `LIMITBREAK_ENABLE_FREE_PROXIES` | `true` | pull from public lists |
| `LIMITBREAK_PROXY_REFRESH_MIN` | `30` | re-pull cadence (minutes) |
| `LIMITBREAK_EXTRA_PROXIES` | `` | comma-separated `http://user:pw@host:port` |
| `LIMITBREAK_PER_HOST_RPS` | `2` | per-host request rate |
| `LIMITBREAK_PER_HOST_BURST` | `5` | per-host burst |
| `LIMITBREAK_MAX_RETRIES` | `5` | per request |
| `LIMITBREAK_FLARESOLVERR_URL` | _unset_ | e.g. `http://flaresolverr:8191/v1` |
| `LIMITBREAK_ENABLE_BROWSER_SOLVER` | `false` | turn on Patchright/Playwright fallback |
| `LIMITBREAK_BROWSER_SOLVER_TIMEOUT` | `45` | seconds to wait for a JS challenge to clear |
| `LIMITBREAK_BROWSER_SOLVER_HEADLESS` | `true` | run Chromium headless (set false to debug) |
| `LIMITBREAK_CAPTCHA_PROVIDER` | _unset_ | `2captcha` / `capsolver` / `anticaptcha` (paid, BYO) |
| `LIMITBREAK_CAPTCHA_API_KEY` | _unset_ | API key for the chosen CAPTCHA provider |
| `LIMITBREAK_DIRECT_FALLBACK` | `true` | if proxy pool empty, allow direct |

## Deploy — pick your favourite free host

> Each option below has a working config file in this repo. None of them require a paid plan to run limit-break for personal use.

### Docker (anywhere)

```bash
docker compose up -d                          # api only
docker compose --profile flaresolverr up -d   # + FlareSolverr (recommended)
docker compose --profile browser up -d        # + Patchright/Playwright image
```

### Render (free)

1. Fork this repo on GitHub.
2. New → Blueprint → point at the fork. Render reads [`render.yaml`](render.yaml).
3. Set `LIMITBREAK_API_KEYS` and `LIMITBREAK_ADMIN_KEY` in the dashboard.

### Railway (free trial → hobby)

```bash
railway up   # uses railway.toml + nixpacks.toml
```

### Fly.io (free allowance)

```bash
fly launch --copy-config --no-deploy   # uses fly.toml
fly volumes create lbdata --size 1
fly deploy
```

### Koyeb (free)

Push to GitHub, point Koyeb at the repo — `koyeb.yaml` is auto-detected.

### Heroku-style (Dokku, CapRover, …)

`Procfile`, `runtime.txt`, and `app.json` are wired up. Just `git push` to your remote.

### VPS (the unkillable option)

```bash
sudo useradd -m -s /usr/sbin/nologin limitbreak
sudo mkdir -p /opt/limit-break /var/lib/limitbreak
sudo chown -R limitbreak:limitbreak /opt/limit-break /var/lib/limitbreak
sudo -u limitbreak git clone https://github.com/limit-break/limit-break /opt/limit-break
cd /opt/limit-break
sudo -u limitbreak python3 -m venv .venv
sudo -u limitbreak .venv/bin/pip install -r requirements.txt selectolax lxml
sudo cp deploy/systemd/limitbreak.service /etc/systemd/system/
sudo cp deploy/nginx/limitbreak.conf /etc/nginx/sites-available/limitbreak
sudo ln -sf /etc/nginx/sites-{available,enabled}/limitbreak
sudo systemctl daemon-reload && sudo systemctl enable --now limitbreak nginx
```

Or with Caddy (auto-HTTPS):

```bash
sudo cp deploy/caddy/Caddyfile /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

### Vercel — _not recommended_

Vercel's Python runtime can't reliably bundle `curl_cffi`'s C library, function timeouts cap at 10–60 s, and there's no persistent SQLite, so the proxy pool resets on every cold start. We ship `vercel.json` as a courtesy but you almost certainly want Render / Fly / a VPS.

## Use it from any language

### Python

```python
import requests
r = requests.post("http://gw/v1/fetch", json={
  "url": "https://example.com",
  "session_id": "alice",
})
print(r.json()["body"])
```

### Node

```js
const r = await fetch("http://gw/v1/fetch", {
  method: "POST",
  headers: {"Content-Type": "application/json"},
  body: JSON.stringify({url: "https://example.com", session_id: "alice"})
});
console.log((await r.json()).body);
```

### Go / curl / Ruby / PHP

It's just HTTP+JSON. There is no SDK; there doesn't need to be.

See `examples/` for runnable scripts.

## Test it

```bash
# Unit (no network)
python tests/test_unit.py

# End-to-end against a running gateway
python -m limitbreak &
sleep 2
python tests/test_e2e.py
```

CI runs both on every push (Python 3.10, 3.11, 3.12 + a Docker build). See `.github/workflows/ci.yml`.

## Project layout

```
limit-break/
├── limitbreak/
│   ├── server.py        FastAPI routes
│   ├── fetcher.py       impersonation + retry + solver fallback chain
│   ├── proxies.py       free-list aggregator + token-bucket per host
│   ├── solvers/         flaresolverr.py, browser.py
│   ├── extractor.py     CSS/XPath/regex
│   ├── dashboard.py     single-file HTML dashboard
│   ├── db.py            sqlite (sessions, host_state, cache, logs)
│   └── config.py        pydantic-settings (LIMITBREAK_*)
├── tests/{test_unit,test_e2e}.py
├── examples/{python_client.py, node_client.mjs, curl_examples.sh}
├── deploy/{systemd,nginx,caddy}/
├── Dockerfile + Dockerfile.browser + docker-compose.yml
├── render.yaml + railway.toml + nixpacks.toml + fly.toml
├── koyeb.yaml + vercel.json + app.json + Procfile + runtime.txt
└── .github/workflows/ci.yml
```

## Legal

`limit-break` is a tool. Use it on sites whose Terms of Service permit automated access, or on your own infrastructure. You are responsible for what you point it at.

## License

MIT.
