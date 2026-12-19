#!/usr/bin/env bash
# Local and CI use the same checkout and test selection, even with a cached image.
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${1:?Pass pytest paths relative to backend/, e.g. tests/test_tasks_api.py}"
image=${BACKEND_TEST_IMAGE:-pies-backend-test:$$}
pg=
gateway_deps=
cleanup() {
  if [[ -n "$gateway_deps" ]]; then docker volume rm "$gateway_deps" >/dev/null || true; fi
  if [[ -n "$pg" ]]; then docker stop -t 3 "$pg" >/dev/null || true; fi
  if [[ -z "${BACKEND_TEST_IMAGE:-}" ]]; then docker image rm "$image" >/dev/null || true; fi
}
trap cleanup EXIT
if [[ -z "${BACKEND_TEST_IMAGE:-}" ]]; then docker build -f backend/Dockerfile -t "$image" .; fi

# Only a shard with PG consumers needs a database. It has no external network,
# persistent data, published port or access to the development database.
options=()
# ZIP round trips import the real gateway, including its installed distribution metadata.
# Prepare it before entering the isolated PostgreSQL network.
case " $* " in
  *" tests "*|*" tests/ "*|*" tests/test_device_prototypes.py"*|*" tests/test_ecosystem_detail.py"*)
    gateway_deps=$(docker volume create)
    docker run --rm -v "$PWD/market_gateway:/src:ro" -v "$gateway_deps:/deps" "$image" \
      sh -ec 'cp -r /src /tmp/gateway && pip install --no-deps --target /deps /tmp/gateway'
    options+=(-v "$gateway_deps:/deps:ro")
    ;;
esac
for target in "$@"; do
  case "${target%%::*}" in
    tests|tests/|tests/test_*_pg.py|tests/test_e2_local_ecosystem.py)
      pg=$(docker run --rm -d --network none -e POSTGRES_PASSWORD=local-test postgres:16-alpine)
      docker exec "$pg" sh -ec 'for i in $(seq 1 60); do
        pg_isready -qh 127.0.0.1 -U postgres && exit 0
        sleep 1
      done; exit 1'
      options+=(--network "container:$pg" -e PIES_TEST_PG_URL=postgresql+psycopg://postgres:local-test@127.0.0.1/postgres)
      break ;;
  esac
done
mkdir -p ci-artifacts/backend
docker run --rm "${options[@]}" -e PIES_JOB_RUNNER_URL="" -e PIES_EMBEDDED_SCHEDULER=false \
  -v "$PWD:/repo:ro" -v "$PWD/ci-artifacts/backend:/ci-artifacts" -w /repo/backend \
  -e PIES_REPO_ROOT=/repo -e PYTHONPATH=/repo:/deps "$image" python -m pytest -p no:cacheprovider -vv -ra \
  --durations=20 --log-cli-level=WARNING "$@" --junitxml=/ci-artifacts/pytest.xml
