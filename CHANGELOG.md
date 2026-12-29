# Changelog

## 2.0.0

### Changed, check before upgrading

See [docs/upgrading.md](docs/upgrading.md).

- The public proxy pool is off unless `LIMITBREAK_ENABLE_FREE_PROXIES=true`.
- The gateway refuses to listen beyond localhost without API keys
  (`LIMITBREAK_ALLOW_OPEN=true` overrides this).
- A request sets one browser profile and language instead of a random one per attempt.
- `max_retries` no longer makes `POST` or `PATCH` repeatable. Send an `idempotency_key`.
- The browser no longer clicks Turnstile checkboxes. Those requests end as
  `challenge_required`, or open a window for you if you turn that on.
- New required dependency: `cryptography`.
- Docker images run as an unprivileged user.

### Added

- `outcome`, `trace_id` and `detection` on every reply, with a per attempt history.
- `inspect` and `extract` for HTML, JSON, XML, feeds, sitemaps, CSV, PDF and images, with
  versioned extraction profiles.
- `render` with screenshots, console and failed request logs, and downloads, optionally in a
  separate browser worker.
- A window that lets you pass a check yourself, and `limitbreak solve`.
- Proxy trust tiers, routes, per site scoring, cooldowns and quarantine.
- Sessions bound to the API key that made them, with cookies encrypted at rest.
- Batches, persistent jobs, schedules, signed webhooks and server sent events.
- Dashboard with traces, domains, proxies, jobs and handoffs. Prometheus metrics.
- Optional PostgreSQL and Redis, plugins, Python and JavaScript clients.
- `limitbreak` commands: `doctor`, `benchmark`, `backup`, `migrate`, `openapi` and more.

### Fixed

- Proxy and target host names that resolve to private addresses are rejected, and names that
  do not resolve no longer pass the check.
- Clearance cookies are no longer shared between sessions or API keys.
- Replies are size limited, including compressed ones.
- Secrets in URLs are masked in logs.

## 1.1.0

- Kaptra as a CAPTCHA provider.
- Security and reliability fixes.
