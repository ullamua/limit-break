#!/usr/bin/env bash
# Run against a started gateway.
set -euo pipefail

GW="${LIMITBREAK_URL:-http://127.0.0.1:8080}"
KEY="${LIMITBREAK_API_KEY:-}"

auth=()
[[ -n "$KEY" ]] && auth=(-H "X-API-Key: $KEY")

echo "--- /health ---"
curl -fsS "$GW/health" | head -c 400; echo

echo "--- /v1/fetch JSON GET ---"
curl -fsS "${auth[@]+"${auth[@]}"}" -H "Content-Type: application/json" \
  -d '{"url":"https://httpbin.org/get","use_proxy":false}' \
  "$GW/v1/fetch" | head -c 400; echo

echo "--- /v1/fetch JSON POST ---"
curl -fsS "${auth[@]+"${auth[@]}"}" -H "Content-Type: application/json" \
  -d '{"url":"https://httpbin.org/post","method":"POST","use_proxy":false,"body":"{\"hello\":\"world\"}","headers":{"Content-Type":"application/json"}}' \
  "$GW/v1/fetch" | head -c 400; echo

echo "--- /v1/extract ---"
curl -fsS "${auth[@]+"${auth[@]}"}" -H "Content-Type: application/json" \
  -d '{"url":"https://example.com","use_proxy":false,"rules":{"title":"css:title","text":"css:p"}}' \
  "$GW/v1/extract" | head -c 400; echo

echo "--- /proxy/<url> transparent mode ---"
curl -fsS "${auth[@]+"${auth[@]}"}" "$GW/proxy/https://httpbin.org/anything?foo=bar&lb_use_proxy=0" | head -c 400; echo
