#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
cleanup() {
  docker run --rm --network none -v "$work:/tmp/run" python:3.12-slim sh -c 'rm -rf /tmp/run/*' || true
  rmdir "$work" || true
  docker image rm "pies-job-runner-test:$$" >/dev/null || true
}
trap cleanup EXIT
JR_DATA_DIR="$work/data"
mkdir -p "$JR_DATA_DIR"
docker build -t "pies-job-runner-test:$$" job_runner
docker run --rm \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v "$JR_DATA_DIR:/data" \
  -v "$PWD/job_runner/tests:/app/tests:ro" \
  -v "$PWD/job_runner/pyproject.toml:/app/pyproject.toml:ro" \
  -e PIES_RUN_DOCKER_TESTS=1 \
  -e PIES_TEST_CONTAINER_ROOT=/data \
  -e PIES_TEST_HOST_ROOT="$JR_DATA_DIR" \
  "pies-job-runner-test:$$" \
  sh -c 'pip install --no-cache-dir "pytest>=8.2" "httpx>=0.27" "ruff>=0.5" && ruff check --no-cache /app && pytest -vv -ra -p no:cacheprovider /app/tests'
