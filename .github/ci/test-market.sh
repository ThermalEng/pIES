#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
cleanup() {
  docker run --rm --network none -v "$work:/tmp/run" python:3.12-slim sh -c 'rm -rf /tmp/run/*' || true
  rmdir "$work" || true
}
trap cleanup EXIT
MKT_WORK="$work/work"
MKT_DIST="$work/dist"
MKT_PW="$work/pw"
mkdir -p "$MKT_WORK" "$MKT_DIST" "$MKT_PW"
if [[ -z "${PIES_PLUGIN_BASE_IMAGE:-}" ]]; then
  docker build -f docker/Dockerfile.plugin-base -t pies-plugin-base:latest docker
fi
docker run --rm \
  -v "$(command -v docker):/usr/local/bin/docker:ro" \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$PWD/contracts:/src/contracts:ro" \
  -v "$PWD/market:/src/market:ro" \
  -v "$MKT_WORK:/mkt-work" \
  -v "$MKT_DIST:/dist" \
  -e PIES_PLUGIN_BASE_IMAGE \
  -e PIES_TEST_CONTAINER_ROOT=/mkt-work \
  -e PIES_TEST_HOST_ROOT="$MKT_WORK" \
  -e PIES_RUN_DOCKER_TESTS=1 \
  python:3.12-slim \
  sh -ec 'apt-get update -qq && apt-get install -qy --no-install-recommends git && cp -a /src/contracts /tmp/contracts && cp -a /src/market /tmp/market && cd /tmp/market && pip install --no-cache-dir -e ".[dev]" && ruff check . && pytest -vv -ra --ignore=tests/official_suite tests && python -m pies_market.build_index --market-root /tmp/market --out-dir /dist --json'
docker run --rm \
  --ipc=host \
  -v "$PWD/market:/src/market:ro" \
  -v "$MKT_DIST:/dist:ro" \
  -v "$MKT_PW:/pw" \
  mcr.microsoft.com/playwright:v1.54.2-noble \
  sh -c 'mkdir -p /pw/market && cp -a /dist /pw/market/dist && cp /src/market/tests/e2e/market-site.spec.ts /pw/market-site.spec.ts && cd /pw && printf "{\"private\":true,\"type\":\"module\"}\n" > package.json && npm install --no-audit --no-fund @playwright/test@1.54.2 && MARKET_DIST_DIR=/pw/market/dist npx playwright test --browser=chromium market-site.spec.ts'
