# Configuration

Environment variables or a `.env` file. Every name starts with `LIMITBREAK_`.


## Access

| Variable | Default | Meaning |
|---|---|---|
| `HOST` | `127.0.0.1`, or `0.0.0.0` with keys | bind address |
| `PORT` | `8080` | port |
| `LOG_LEVEL` | `info` | log level |
| `API_KEYS` | empty | comma separated keys |
| `ADMIN_KEY` | empty | turns admin routes on |
| `CORS_ORIGINS` | empty | comma separated origins |
| `ALLOW_OPEN` | `false` | allow listening beyond localhost without keys |
| `PER_KEY_RPS` | `0.0` | requests per second per key, 0 for no limit |
| `REQUEST_MAX_BODY_BYTES` | `26214400` | largest request body |

## Safety

| Variable | Default | Meaning |
|---|---|---|
| `ALLOW_PRIVATE_TARGETS` | `false` | allow local and private addresses |
| `VERIFY_TLS` | `true` | check certificates |
| `SECRET_KEY` | empty | encrypts cookies and job payloads, a key file is made if empty |
| `LOG_RETENTION_DAYS` | `7` | how long request logs are kept |
| `DEBUG_LOG_URLS` | `false` | store full URLs, secrets included |

## Storage

| Variable | Default | Meaning |
|---|---|---|
| `DB_PATH` | `./limitbreak.db`, or `/data/limitbreak.db` | SQLite file |
| `DATABASE_URL` | empty | PostgreSQL instead of SQLite |
| `REDIS_URL` | empty | shared rate limits |
| `SESSIONS_ENABLED` | `true` | store sessions |
| `SESSION_TTL_DAYS` | `30` | session lifetime |
| `CACHE_MAX_BODY_BYTES` | `5242880` | largest cached reply |
| `CACHE_SWEEP_SECONDS` | `300` | cleanup interval |

## Proxies

| Variable | Default | Meaning |
|---|---|---|
| `USER_PROXIES` | empty | your own proxies |
| `MANAGED_PROXIES` | empty | paid or company proxies |
| `ENABLE_FREE_PROXIES` | `false` | use public proxy lists |
| `DIRECT_FALLBACK` | `true` | connect directly when no proxy is left |
| `FREE_PROXY_REFRESH_SECONDS` | `1800` | public list refresh |
| `PROXY_HEALTH_TIMEOUT` | `8.0` | seconds per health check |
| `PROXY_HEALTH_CONCURRENCY` | `60` | health checks at once |
| `PROXY_HEALTH_BATCH` | `300` | proxies per round |
| `PROXY_HEALTH_RECHECK_SECONDS` | `600` | recheck interval |
| `PROXY_MAX_CONCURRENCY` | `16` | requests at once per proxy |

## Requests

| Variable | Default | Meaning |
|---|---|---|
| `REQUEST_TIMEOUT` | `25.0` | seconds per attempt |
| `TOTAL_TIMEOUT` | `90.0` | seconds for all attempts |
| `MAX_CONCURRENCY` | `100` | requests in flight |
| `MAX_RETRIES` | `5` | attempts per request |
| `RETRY_BACKOFF_BASE` | `0.6` | first retry delay |
| `RETRY_BACKOFF_CAP` | `12.0` | longest wait, also for Retry-After |
| `PER_HOST_RPS` | `4.0` | rate limit per site, 0 for none |
| `PER_HOST_BURST` | `10` | burst per site |
| `FOLLOW_REDIRECTS` | `true` | follow redirects |
| `MAX_RESPONSE_BYTES` | `26214400` | largest reply after decompression |
| `DEFAULT_PROFILE` | `chrome142` | curl_cffi browser profile |
| `ACCEPT_LANGUAGE` | `en-US,en;q=0.9` | default language header |
| `BREAKER_FAILURES` | `10` | failures before a site is paused |
| `BREAKER_COOLDOWN` | `30.0` | seconds paused |

## Browser and other fallbacks

| Variable | Default | Meaning |
|---|---|---|
| `ENABLE_BROWSER_SOLVER` | `false` | use the browser for challenge pages and render |
| `BROWSER_SOLVER_TIMEOUT` | `45` | seconds per page |
| `BROWSER_SOLVER_HEADLESS` | `true` | run without a window |
| `BROWSER_EXECUTABLE` | empty | use this Chromium |
| `HANDOFF_WINDOW` | `false` | open a window when a site asks for a person |
| `HANDOFF_TIMEOUT` | `180` | seconds to wait for you |
| `HANDOFF_KEEP_OPEN` | `false` | wait until you close the window |
| `BROWSER_WORKER_URL` | empty | separate browser service |
| `BROWSER_WORKER_TOKEN` | empty | its shared secret |
| `BROWSER_MAX_PAGES` | `4` | pages at once |
| `BROWSER_RECYCLE_AFTER` | `50` | restart the browser after this many pages |
| `BROWSER_MAX_DOWNLOAD_BYTES` | `10485760` | largest download |
| `FLARESOLVERR_URL` | empty | FlareSolverr address |
| `FLARESOLVERR_TIMEOUT` | `60` | seconds |
| `CAPTCHA_PROVIDER` | empty | 2captcha, capsolver, anticaptcha or kaptra |
| `CAPTCHA_API_KEY` | empty | provider key |
| `CAPTCHA_TIMEOUT` | `150` | seconds to wait for an answer |
| `CAPTCHA_PROXY` | empty | proxy for Kaptra tasks |

## Jobs and processing

| Variable | Default | Meaning |
|---|---|---|
| `JOB_WORKERS` | `2` | job workers in the server |
| `JOB_ITEM_CONCURRENCY` | `4` | URLs at once per job |
| `JOB_RETENTION_DAYS` | `7` | how long finished jobs are kept |
| `WEBHOOK_SECRET` | empty | signs webhooks, falls back to the secret key |
| `BATCH_MAX_URLS` | `50` | URLs per batch |
| `JOB_MAX_URLS` | `1000` | URLs per job |
| `ENABLE_OCR` | `false` | read text from images and scans |
| `ENABLE_TRANSCRIPTION` | `false` | transcribe audio and video |
| `TRANSCRIPTION_MODEL` | `base` | faster-whisper model |
| `MAX_DOCUMENT_PAGES` | `200` | PDF pages read |
| `MAX_IMAGE_PIXELS` | `25_000_000` | largest image for OCR |
| `MAX_MEDIA_SECONDS` | `1800` | longest media to transcribe |
| `PLUGINS` | empty | plugin modules |
