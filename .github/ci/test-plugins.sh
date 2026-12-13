#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${1:?Pass pytest paths relative to market/, e.g. tests/official_suite}"
image=${BACKEND_TEST_IMAGE:-pies-official-suite-test:$$}
if [[ -z "${BACKEND_TEST_IMAGE:-}" ]]; then
  trap 'docker image rm "$image" >/dev/null || true' EXIT
  docker build -f backend/Dockerfile -t "$image" .
fi
docker run --rm -v "$PWD:/repo:ro" -v "$PWD/manual:/manual:ro" \
  -e PIES_REPO_ROOT=/repo -e SHARD_INDEX="${SHARD_INDEX:-1}" \
  -e PYTHONPATH="/repo:/repo/market:/repo/backend:/repo/backend/tests:/repo/market/tests/official_suite" \
  -w /repo/market "$image" sh -ec '
    if [ "$SHARD_INDEX" = "1" ]; then
      ruff check --no-cache official_shared artifacts/ies tests/official_suite
    fi
    exec pytest -vv -ra -p no:cacheprovider "$@"
  ' sh "$@"
