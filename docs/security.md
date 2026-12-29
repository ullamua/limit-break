# Security and threat model

limit-break fetches URLs that callers choose, so the main risks are a caller reaching things
they should not, a hostile page attacking the gateway, and secrets ending up where they can be
read.

| Risk | What protects against it |
|---|---|
| Reaching internal services or cloud metadata | every address a name resolves to is checked, the connection is pinned to it, redirects are checked again, browser traffic goes through the same check |
| Someone else using your gateway | API keys, separate admin key, localhost only without keys, per key rate limit |
| One caller reading another's data | sessions, jobs, traces, profiles and handoffs belong to the key that made them |
| Secrets in logs or the database | URL and proxy secrets are masked, cookies and job payloads are encrypted, API keys are stored only as a short hash |
| Huge or hostile replies | size limits after decompression, total deadline, parsers run with limits, OCR and transcription in a child process |
| Hostile pages in the browser | short lived contexts, page and time limits, private addresses blocked, optional separate worker container |
| Scripts in proxied pages | `Content-Security-Policy: sandbox` |
| Untrusted public proxies | off by default, only plain reads without cookies or credentials, TLS stays verified |

## What it does not cover

- Anyone with an API key can fetch any public address as your server. Give keys only to people
  you trust.
- Also block private ranges and metadata addresses at the firewall when the gateway runs near
  anything valuable. See `deploy/firewall`.
- The Chromium sandbox is off, as usual for headless browsers in containers. Use the separate
  browser worker if you render pages you do not trust.
- A proxy operator can see where you connect, and everything sent over plain `http`.
- `LIMITBREAK_HANDOFF_WINDOW` lets any API caller open a window on your desktop. Turn it on only
  on a machine you use yourself.
- `LIMITBREAK_ALLOW_PRIVATE_TARGETS`, `LIMITBREAK_VERIFY_TLS=false`, `LIMITBREAK_ALLOW_OPEN` and
  `LIMITBREAK_DEBUG_LOG_URLS` each switch a protection off.

## Keys and backups

Cookies are encrypted with `LIMITBREAK_SECRET_KEY`, or with a key file created next to the
database (`limitbreak.db.key`). `limitbreak backup` copies the database only. Keep the key with
your backups, stored separately, or saved sessions cannot be read again.
