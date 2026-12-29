# Upgrading from 1.x

1. Back up `limitbreak.db`.
2. Install 2.0 and run `limitbreak migrate`. The server also does this on start. Sessions and
   your own proxies are carried over. Old request logs, the cache and public proxies are not.
3. Read the list below and run `limitbreak doctor`.

| If you relied on | Do this |
|---|---|
| Public proxies being on | `LIMITBREAK_ENABLE_FREE_PROXIES=true` |
| An open port without API keys | set `LIMITBREAK_API_KEYS`, or `LIMITBREAK_ALLOW_OPEN=true` if something else protects it |
| Random browser profiles | send `impersonate` per request |
| `max_retries` repeating a `POST` | send `idempotency_key`, if the site supports it |
| The browser ticking Turnstile | `limitbreak solve`, or `LIMITBREAK_HANDOFF_WINDOW=true` |

## Docker

The container now runs as user `10001`. On start it takes ownership of `/data`, so volumes made
by 1.x keep working. If you run the container with `--user`, fix the ownership yourself.

Plain `docker run` needs a key, because the container listens on all interfaces:

```bash
docker run -p 8080:8080 -v limitbreak_data:/data -e LIMITBREAK_API_KEYS=your-long-key limitbreak:2
```

## Code that imports limitbreak

`blocks.py` became `detect.py`, the extractor moved to `limitbreak/extract/`, and the built in
dashboard moved to `limitbreak/web/`. The HTTP API keeps the 1.x routes and fields and adds new
ones.
