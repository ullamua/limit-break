# Deployment

Set `LIMITBREAK_API_KEYS` anywhere other machines can reach the gateway.

| Where | How |
|---|---|
| Docker | `docker compose up -d` (published on localhost only) |
| Docker with browser worker | `docker compose --profile browser up -d`, set `LIMITBREAK_BROWSER_WORKER_URL=http://browser:8090` and a token |
| Render | New, Blueprint, pick your fork. Keys are generated for you |
| Railway | set `LIMITBREAK_API_KEYS`, then `railway up` |
| Fly.io | `fly launch --copy-config --no-deploy`, create the volume, `fly secrets set LIMITBREAK_API_KEYS=...`, `fly deploy` |
| Koyeb | uses `koyeb.yaml`, set `LIMITBREAK_API_KEYS` |
| Heroku style | `Procfile` and `app.json` |
| Vercel | not recommended: no lasting storage, short timeouts, and it will not start without keys |

## Your own server

```bash
sudo useradd -r -s /usr/sbin/nologin limitbreak
sudo git clone https://github.com/ullamua/limit-break /opt/limit-break
sudo python3 -m venv /opt/limit-break/.venv
sudo /opt/limit-break/.venv/bin/pip install /opt/limit-break
sudo mkdir -p /var/lib/limitbreak && sudo chown limitbreak: /var/lib/limitbreak
sudo cp /opt/limit-break/deploy/systemd/limitbreak.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now limitbreak
```

Settings go in `/etc/limitbreak.env`. Reverse proxy examples are in `deploy/nginx` and
`deploy/caddy`.

## Several processes

SQLite is enough for one machine. To run several gateway or worker processes against one state:

```bash
export LIMITBREAK_DATABASE_URL=postgresql://user:password@host:5432/limitbreak
export LIMITBREAK_REDIS_URL=redis://host:6379/0
export LIMITBREAK_SECRET_KEY=the-same-long-value-everywhere
limitbreak serve --workers 4
limitbreak worker --concurrency 4
```

## Locked dependencies

`requirements.lock` pins every dependency with hashes and is what the Docker images install.
Rebuild it after changing dependencies:

```bash
pip install pip-tools
pip-compile --generate-hashes --strip-extras --extra browser --extra postgres --extra redis \
  --extra documents -o requirements.lock pyproject.toml
```
