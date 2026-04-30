#!/usr/bin/env bash
# Quick smoke test you can copy-paste line-by-line.
set -euo pipefail

GW="${LIMITBREAK_URL:-http://127.0.0.1:8080}"
KEY="${LIMITBREAK_API_KEY:-}"

auth=()
[[ -n "$KEY" ]] && auth=(-H "X-API-Key: $KEY")

echo "--- /health ---"
curl -fsS "$GW/health" | head -c 400; echo

echo "--- /v1/fetch JSON GET ---"
curl -fsS "${auth[@]}" -H "Content-Type: application/json" \
  -d '{"url":"https://httpbin.org/get","use_proxy":false}' \
  "$GW/v1/fetch" | head -c 400; echo

echo "--- /v1/fetch JSON POST ---"
curl -fsS "${auth[@]}" -H "Content-Type: application/json" \
  -d '{"url":"https://httpbin.org/post","method":"POST","use_proxy":false,"body":"{\"hello\":\"world\"}","headers":{"Content-Type":"application/json"}}' \
  "$GW/v1/fetch" | head -c 400; echo

echo "--- /v1/extract ---"
curl -fsS "${auth[@]}" -H "Content-Type: application/json" \
  -d '{"url":"https://example.com","use_proxy":false,"rules":{"title":"css:h1","links":"css:a::attr=href::all"}}' \
  "$GW/v1/extract" | head -c 400; echo

echo "--- /proxy/<url> transparent mode ---"
curl -fsS "${auth[@]}" "$GW/proxy/https://httpbin.org/anything?foo=bar" | head -c 400; echo
