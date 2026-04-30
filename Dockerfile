FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl tini \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-extras.txt ./
RUN pip install -r requirements.txt

# Optional: include selectolax + lxml for /v1/extract.
# Browser solver (patchright) is intentionally NOT installed in the base image
# because Chromium is huge — see Dockerfile.browser for that variant.
RUN pip install selectolax>=0.3.21 lxml>=5.2

COPY limitbreak ./limitbreak
COPY pyproject.toml README.md ./

# Default DB location — mount a volume here in production.
ENV LIMITBREAK_DB_PATH=/data/limitbreak.db \
    LIMITBREAK_HOST=0.0.0.0 \
    LIMITBREAK_PORT=8080
RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD curl -fsS http://127.0.0.1:${LIMITBREAK_PORT:-8080}/health || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "limitbreak"]
