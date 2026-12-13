#!/usr/bin/env bash
# Run an explicit list on the isolated stack started by start-stack.sh.
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${COMPOSE_PROJECT_NAME:?Use the test stack project}"
: "${1:?Pass one or more spec filenames}"
compose=(docker compose -f docker-compose.yml -f .github/ci/docker-compose.yml --profile e2e)
regular=()
queued=()
port=80
for spec in "$@"; do
  case "$spec" in
    queued-task-cancel.spec.ts) queued+=("$spec") ;;
    finance-entry-port.spec.ts) port=8081; regular+=("$spec") ;;
    *) regular+=("$spec") ;;
  esac
done
"${compose[@]}" build e2e
run_chromium() {
  local group=$1
  shift
  "${compose[@]}" run --rm --no-deps -e "E2E_APP_URL=http://web:$port" \
    -e "E2E_OUTPUT_DIR=/app/e2e/test-results/$group" e2e \
    npx playwright test --project=chromium "$@"
}
if (( ${#regular[@]} )); then run_chromium main "${regular[@]}"; fi
if (( ${#queued[@]} )); then
  # Keep PostgreSQL, Redis and the runner. Recreate nginx with the new API address.
  set_scheduler() {
    TEST_SCHEDULER=$1 "${compose[@]}" up --no-build --no-deps --force-recreate --wait backend web
  }
  trap 'set_scheduler true' EXIT
  set_scheduler false
  run_chromium queued "${queued[@]}"
fi
