#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
trap 'docker image rm "pies-market-gateway-test:$$" >/dev/null || true' EXIT
docker run --rm \
  -v "$PWD/contracts:/src/contracts:ro" \
  -v "$PWD/market:/src/market:ro" \
  -v "$PWD/market_gateway:/src/market_gateway:ro" \
  python:3.12-slim \
  sh -c 'cp -a /src/contracts /tmp/contracts && cp -a /src/market /tmp/market && cp -a /src/market_gateway /tmp/market_gateway && cd /tmp/market_gateway && pip install --no-cache-dir -e /tmp/market -e ".[dev]" && ruff check --no-cache . && pytest -vv -ra -p no:cacheprovider tests'
docker build -f market_gateway/Dockerfile -t "pies-market-gateway-test:$$" .
docker run --rm -e MARKET_HMAC_SECRET=ci-health-secret "pies-market-gateway-test:$$" \
  python -c "import os, urllib.request, subprocess, time; assert os.geteuid() == 10001; p = subprocess.Popen(['uvicorn', 'pies_market_gateway.app:create_app', '--factory', '--host', '127.0.0.1', '--port', '18020']); time.sleep(2); r = urllib.request.urlopen('http://127.0.0.1:18020/healthz', timeout=5); assert r.status == 200; p.terminate(); p.wait(5)"
