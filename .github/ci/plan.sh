#!/usr/bin/env bash
# Print the same key=value plan locally and to GitHub Actions.
set -euo pipefail
cd "$(dirname "$0")/../.."
run=false
if [[ ${1:-} == --run ]]; then run=true; shift; fi
base=${1-HEAD}
work=$(mktemp -d)
trap 'rm -f "$work/changed" "$work/plan"; rmdir "$work"' EXIT
if [[ -n "$base" ]] && git cat-file -e "${base}^{commit}" 2>/dev/null; then
  git diff --name-only --no-renames -z "$base" > "$work/changed"
  git ls-files --others --exclude-standard -z >> "$work/changed"
else
  printf '__FULL__\0' > "$work/changed"
fi
selector=(docker run --rm --network none -v "$PWD:/repo:ro" -v "$work:/out" -w /repo
          python:3.12-alpine python .github/ci/select_tests.py)
"${selector[@]}" --self-test >&2
"${selector[@]}" --changed /out/changed --output /out/plan \
  --event "${EVENT_NAME:-push}" --pr-action "${PR_ACTION:-}" --full "${FULL_SUITE:-false}" >&2
if ! $run; then cat "$work/plan"; exit; fi
# Local serial replay. Never source a plan containing paths from the checkout.
export TEST_OPS=false
if grep -qx 'ops_run=true' "$work/plan"; then export TEST_OPS=true; fi
while IFS='=' read -r field value <&3; do
  [[ -n "$value" ]] || continue
  read -r -a paths <<< "$value"
  case "$field" in
    backend_tests) bash .github/ci/test-backend.sh "${paths[@]}" ;;
    frontend_tests) bash .github/ci/test-frontend-logic.sh "${paths[@]}" ;;
    plugins_tests) bash .github/ci/test-plugins.sh "${paths[@]}" ;;
    browser_specs) bash .github/ci/test-stack.sh "${paths[@]}" ;;
    startup_run) if [[ $value == true ]]; then bash .github/ci/test-stack.sh; fi ;;
    job_runner_run|market_run|gateway_run)
      suite=${field%_run}
      if [[ $value == true ]]; then bash ".github/ci/test-${suite//_/-}.sh"; fi ;;
  esac
done 3< "$work/plan"
