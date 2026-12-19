#!/usr/bin/env bash
# No arguments: cold start and optional ops drill. Spec names: isolated browser lane.
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
export CI_TEST_DATA_DIR="$work/data"
export COMPOSE_PROJECT_NAME="pies-test-${work##*.}"
COMPOSE_PROJECT_NAME=${COMPOSE_PROJECT_NAME,,}
export PIES_PORT=127.0.0.1:0
compose=(docker compose -f docker-compose.yml -f .github/ci/docker-compose.yml --profile e2e)
cleanup() {
  if (( $? )); then "${compose[@]}" logs --no-color --tail=150 || true; fi
  "${compose[@]}" down --remove-orphans || return
  # Compose --rmi local can also remove shared images built FROM the plugin base.
  for image in backend job_runner web e2e plugin_base; do
    docker image rm "$COMPOSE_PROJECT_NAME-$image:latest" >/dev/null 2>&1 || true
  done
  docker image ls --format '{{.Repository}}:{{.Tag}}' --filter "reference=$COMPOSE_PROJECT_NAME/plugin/*:*" |
    while read -r image; do docker image rm "$image" >/dev/null || true; done
  docker run --rm --network none -v "$work:/tmp/run" postgres:16-alpine sh -c 'rm -rf /tmp/run/data /tmp/run/ops'
  rmdir "$work"
}
trap cleanup EXIT
bash .github/ci/start-stack.sh
if (( $# )); then
  bash .github/ci/test-browser.sh "$@"
elif [[ ${TEST_OPS:-false} == true ]]; then
  bash .github/ci/test-ops.sh "$work/ops"
fi
