#!/usr/bin/env bash
# Run only on the fresh stack owned by test-stack.sh. No checkout of the user's repository.
set -euo pipefail
work=${1:?Pass the disposable ops directory}
project=${COMPOSE_PROJECT_NAME:?}
[[ "$project" == pies-test-* && "${CI_TEST_DATA_DIR:?}" == "${work%/ops}/data" ]] || exit 2
mkdir -p "$work/tmp"
export TMPDIR="$work/tmp"
files=(-f "$PWD/docker-compose.yml" -f "$PWD/.github/ci/docker-compose.yml")
compose=(docker compose -p "$project" "${files[@]}")
ops=(bash scripts/pies-ops.sh --dir "$work" -p "$project" "${files[@]}" --deploy-config "$work/pies.toml")
probe() {
  docker run --rm --network "${project}_default" -v "$work:/probe" \
    -v "$PWD/.github/ci/ops_probe.py:/ops_probe.py:ro" "$project-backend" python /ops_probe.py "$1"
}
sql() {
  "${compose[@]}" exec -T postgres psql -U pies -d pies -v ON_ERROR_STOP=1 -Atc "$1"
}
# Remove only aliases created by this drill. Stack images belong to test-stack.sh.
rollback_tags() {
  docker run --rm --network none -v "$work/backups/state:/state:ro" python:3.12-alpine python -c '
import json
state = json.load(open("/state/last-upgrade.json"))
for image in [*state["rollback_images"].values(), *state["rollback_plugin_images"]]:
    print(image["tag"])
'
}
cleanup() {
  if [[ -f "$work/backups/state/last-upgrade.json" ]]; then
    while read -r tag; do
      if [[ $tag == pies-rollback-*:* ]]; then docker image rm "$tag" >/dev/null; fi
    done < <(rollback_tags)
  fi
}
trap cleanup EXIT

printf 'OPS_MARKER=original\n' > "$work/.env"
printf 'slots=1\n' > "$work/pies.toml"
probe seed
# A non-public schema in the dump causes a real CREATE SCHEMA conflict after
# DROP public. It is removed before the successful retry and before upgrade.
sql 'CREATE SCHEMA ops_conflict'
archive="$work/initial.tar.gz"
"${ops[@]}" backup --out "$archive"
"${ops[@]}" verify "$archive"
[[ -s "$archive.sha256" ]]
tar -xzf "$archive" -C "$work"
docker run --rm --network none -v "$work:/probe" python:3.12-alpine python -c '
import json, pathlib
path = pathlib.Path("/probe/pies-backup/manifest.json")
doc = json.loads(path.read_text())
assert doc["schema"] == "ies.ops-backup" and doc["schema_version"] == "1.0.0"
assert set(doc["files"]) == {"db.dump", "objects.tar.gz", "config/.env", "config/pies.toml"}
assert doc["schema_migrations"]
doc["files"] = dict.fromkeys(doc["files"])
path.write_text(json.dumps(doc))
'
tar -C "$work" -czf "$work/invalid.tar.gz" pies-backup
if "${ops[@]}" verify "$work/invalid.tar.gz" > "$work/verify.log" 2>&1; then exit 1; fi
grep -F 'Invalid manifest files declaration' "$work/verify.log"

printf 'OPS_MARKER=changed\n' > "$work/.env"
printf 'slots=2\n' > "$work/pies.toml"
probe mutate
if "${ops[@]}" restore "$archive" --yes --restore-env --skip-safety-backup > "$work/failure.log" 2>&1; then
  echo 'Expected restore to abort on SQL error' >&2
  exit 1
fi
grep -F 'schema "ops_conflict" already exists' "$work/failure.log"
grep -qx OPS_MARKER=changed "$work/.env"
"${compose[@]}" up -d --no-build --wait web
probe failed
sql 'DROP SCHEMA ops_conflict'
"${ops[@]}" restore "$archive" --yes --restore-env
grep -qx OPS_MARKER=original "$work/.env"
grep -qx slots=1 "$work/pies.toml"
safety=("$work"/backups/pre-restore-*.tar.gz)
tar -xOf "${safety[0]}" pies-backup/config/.env | grep -qx OPS_MARKER=changed
tar -xOf "${safety[0]}" pies-backup/config/pies.toml | grep -qx slots=2
probe restored
sql 'DROP SCHEMA ops_conflict'

# Rebuild from the same checkout. Remove only this project's solver tag to
# exercise the missing-image case caused by a plugin replacement.
solver=$(sql "SELECT image_ref FROM local_artifacts WHERE kind='solver' AND install_status='ready'")
[[ $solver == "$project"/plugin/ies.solver.highs:* ]]
before=$(docker image inspect --format '{{.Id}}' "$solver")
"${ops[@]}" upgrade --allow-dirty
tags=$(rollback_tags)
for service in backend web job-runner; do
  grep -Eq "^pies-rollback-$service:[0-9]{14}$" <<< "$tags"
done
count=$(sql "SELECT count(DISTINCT image_ref) FROM local_artifacts WHERE install_status='ready'")
[[ $(grep -Ec '^pies-rollback-plugin-[0-9]+:[0-9]{14}$' <<< "$tags") == "$count" ]]
probe mutate
docker image rm "$solver"
printf 'OPS_MARKER=after-upgrade\n' > "$work/.env"
printf 'slots=3\n' > "$work/pies.toml"
"${ops[@]}" rollback --yes
grep -qx OPS_MARKER=after-upgrade "$work/.env"
grep -qx slots=3 "$work/pies.toml"
[[ $(docker image inspect --format '{{.Id}}' "$solver") == "$before" ]]
probe rollback

# Recreate all five services on empty volumes. A successful read here must
# come from the archive, including the objects behind the result endpoints.
"${compose[@]}" down
empty="$work/empty"
export CI_TEST_DATA_DIR="$empty/data"
mkdir -p "$CI_TEST_DATA_DIR"
bash scripts/pies-ops.sh --dir "$empty" -p "$project" "${files[@]}" \
  --deploy-config "$empty/pies.toml" restore "$archive" --yes
grep -qx OPS_MARKER=original "$empty/.env"
grep -qx slots=1 "$empty/pies.toml"
probe empty
[[ -z $(ls -A "$TMPDIR") ]]
