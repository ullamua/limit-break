FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl tini \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

COPY limitbreak ./limitbreak
COPY deploy/entrypoint.sh /usr/local/bin/entrypoint

ENV HOME=/tmp \
    LIMITBREAK_DB_PATH=/data/limitbreak.db \
    LIMITBREAK_HOST=0.0.0.0 \
    LIMITBREAK_PORT=8080
RUN useradd --system --uid 10001 --user-group limitbreak \
    && mkdir -p /data && chown limitbreak:limitbreak /data && chmod 755 /usr/local/bin/entrypoint
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD curl -fsS http://127.0.0.1:${LIMITBREAK_PORT:-8080}/health || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint"]
CMD ["python", "-m", "limitbreak"]
