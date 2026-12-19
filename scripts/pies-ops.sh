#!/usr/bin/env bash
# pIES 单机一键一致性备份、校验、恢复、升级与回滚运维工具（Linux / macOS）
#
# 设计原则：
# - 宿主机零 Python / psql 客户端依赖，仅依赖 Docker 与 Docker Compose v2、tar、sha256sum/shasum。
# - backup / restore 期间短停 web + backend 写入面，确保 PostgreSQL 与 /data/objects 强一致；
#   异常退出由 EXIT trap 自动拉起服务，不留下半停服状态。
# - /data/objects 的打包与原子替换通过 backend 镜像挂载同一 /data 卷执行，规避 Linux bind mount root 权限冲突。
# - 备份包格式：ies.ops-backup@1.0.0（与 scripts/pies-ops.ps1 100% 跨平台互通）。
#
# 用法：
#   bash scripts/pies-ops.sh backup   [--out <目录或文件>] [--keep <N>] [--no-restart]
#   bash scripts/pies-ops.sh verify   <备份包.tar.gz>
#   bash scripts/pies-ops.sh restore  <备份包.tar.gz> [--yes] [--skip-safety-backup] [--restore-env]
#   bash scripts/pies-ops.sh upgrade  [--tag <标签> | --branch <分支>] [--mirror cn|global] [--allow-dirty] [--auto-rollback]
#   bash scripts/pies-ops.sh rollback [<备份包.tar.gz>] [--yes]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
COMPOSE_PROJECT=""
COMPOSE_FILES=()
ENV_FILE=""

SUBCMD=""
BACKUP_OUT=""
KEEP_COUNT=""
NO_RESTART=0
ASSUME_YES=0
SKIP_SAFETY_BACKUP=0
RESTORE_ENV=0
UPGRADE_TAG=""
UPGRADE_BRANCH=""
UPGRADE_MIRROR=""
ALLOW_DIRTY=0
AUTO_ROLLBACK=0
TARGET_ARCHIVE=""

RESTART_SERVICES_ON_EXIT=()
TMP_DIRS_TO_CLEAN=()

info() { printf '\033[1;34m[pies-ops]\033[0m %s\n' "$*"; }
ok()   { printf '\033[1;32m[完成]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[提示]\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31m[错误]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
pIES 单机一键一致性运维工具（Linux / macOS）

用法：
  bash scripts/pies-ops.sh [全局选项] <子命令> [子命令选项]

全局选项：
  --dir <路径>              指定 pIES 仓库目录（默认脚本上级目录）
  -p, --compose-project <名> 指定 Docker Compose 项目名（默认使用 docker-compose.yml 中 name: pies）
  -f, --compose-file <文件>  指定 Compose 文件（可重复传入，默认 <dir>/docker-compose.yml）
  --env-file <文件>         指定 .env 文件路径（默认 <dir>/.env）
  -h, --help                显示帮助

子命令：
  backup   [--out <目录|文件>] [--keep <N>] [--no-restart]
           短停 web+backend，生成强一致备份包（PostgreSQL + /data/objects + 配置 + SHA-256 清单）并自动拉起服务

  verify   <备份包.tar.gz>
           只读校验备份包伴生 .sha256、manifest.json 逐文件摘要与 pg_restore --list 可读性

  restore  <备份包.tar.gz> [--yes] [--skip-safety-backup] [--restore-env]
           校验后自动打 pre-restore 兜底备份，单事务还原 PostgreSQL 与原子替换 /data/objects，清理可重建缓存并拉起全栈

  upgrade  [--tag <标签> | --branch <分支>] [--mirror cn|global] [--allow-dirty] [--auto-rollback]
           标记旧镜像为 pies-rollback-*，自动备份并记录 last-upgrade.json，切代码重建并验证 /api/readyz；
           指定 --auto-rollback 时失败自动回滚

  rollback [<备份包.tar.gz>] [--yes]
           默认读取最近一次 upgrade 记录，优先复用本地 pies-rollback-* 旧镜像秒级回切并恢复升级前快照
EOF
}

cleanup_on_exit() {
  local rc=$?
  if ((${#RESTART_SERVICES_ON_EXIT[@]} > 0)); then
    warn "退出清理：尝试恢复已暂停的服务 (${RESTART_SERVICES_ON_EXIT[*]})..."
    dc up -d "${RESTART_SERVICES_ON_EXIT[@]}" >/dev/null 2>&1 || true
  fi
  if ((${#TMP_DIRS_TO_CLEAN[@]} > 0)); then
    local d
    for d in "${TMP_DIRS_TO_CLEAN[@]}"; do
      [[ -n "$d" && -d "$d" ]] && rm -rf "$d" || true
    done
  fi
  exit "$rc"
}
trap cleanup_on_exit EXIT

make_tmp_dir() {
  local d
  d="$(mktemp -d "${TMPDIR:-/tmp}/pies-ops.XXXXXX")"
  TMP_DIRS_TO_CLEAN+=("$d")
  printf '%s' "$d"
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || fail "缺少必需命令：$1"
}

sha256_file() {
  local file="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$file" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$file" | awk '{print $1}'
  else
    fail "缺少 sha256sum 或 shasum 命令"
  fi
}

file_size_bytes() {
  local file="$1"
  wc -c < "$file" | tr -d '[:space:]'
}

json_escape() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//$'\n'/\\n}"
  s="${s//$'\r'/\\r}"
  s="${s//$'\t'/\\t}"
  printf '%s' "$s"
}

read_env_var() {
  local key="$1"
  local default_val="${2:-}"
  if [[ -f "$ENV_FILE" ]]; then
    local val
    val="$(awk -F= -v k="$key" '
      /^[[:space:]]*#/ || /^[[:space:]]*$/ { next }
      {
        raw_k = $1
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", raw_k)
        if (raw_k == k) {
          v = substr($0, index($0, "=") + 1)
          gsub(/^[[:space:]]+|[[:space:]]+$/, "", v)
          gsub(/\r$/, "", v)
          if ((v ~ /^".*"$/) || (v ~ /^\x27.*\x27$/)) {
            v = substr(v, 2, length(v) - 2)
          }
          found = v
        }
      }
      END { if (found != "") print found }
    ' "$ENV_FILE")"
    if [[ -n "$val" ]]; then
      printf '%s' "$val"
      return 0
    fi
  fi
  printf '%s' "$default_val"
}

dc() {
  local args=(docker compose)
  if [[ -n "$COMPOSE_PROJECT" ]]; then
    args+=(-p "$COMPOSE_PROJECT")
  fi
  if [[ -f "$ENV_FILE" ]]; then
    args+=(--env-file "$ENV_FILE")
  fi
  local f
  for f in "${COMPOSE_FILES[@]}"; do
    args+=(-f "$f")
  done
  "${args[@]}" "$@"
}

resolve_defaults() {
  REPO_DIR="$(cd "$REPO_DIR" && pwd)"
  if ((${#COMPOSE_FILES[@]} == 0)); then
    COMPOSE_FILES=("${REPO_DIR}/docker-compose.yml")
  fi
  if [[ -z "$ENV_FILE" ]]; then
    ENV_FILE="${REPO_DIR}/.env"
  fi
  [[ -f "${COMPOSE_FILES[0]}" ]] || fail "未找到 Compose 文件：${COMPOSE_FILES[0]}"
  require_cmd docker
  require_cmd tar
  docker compose version >/dev/null 2>&1 || fail "未检测到 Docker Compose v2（docker compose）"
}

resolve_db_creds() {
  DB_NAME="$(read_env_var "PIES_DB_NAME" "pies")"
  DB_USER="$(read_env_var "PIES_DB_USER" "pies")"
}

detect_pies_version() {
  local ver=""
  ver="$(dc exec -T backend python3 -c "import iesplan; print(iesplan.__version__)" 2>/dev/null | tr -d '[:space:]' || true)"
  if [[ -z "$ver" && -f "${REPO_DIR}/backend/pyproject.toml" ]]; then
    ver="$(awk -F'"' '/^version[[:space:]]*=/ {print $2; exit}' "${REPO_DIR}/backend/pyproject.toml" 2>/dev/null || true)"
  fi
  printf '%s' "${ver:-unknown}"
}

detect_git_meta() {
  GIT_REF=""
  GIT_COMMIT=""
  if command -v git >/dev/null 2>&1 && git -C "$REPO_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    GIT_COMMIT="$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || true)"
    GIT_REF="$(git -C "$REPO_DIR" symbolic-ref --short HEAD 2>/dev/null || git -C "$REPO_DIR" describe --tags --exact-match 2>/dev/null || printf 'detached')"
  fi
}

service_container_id() {
  local svc="$1"
  dc ps -q "$svc" 2>/dev/null | head -n 1 || true
}

service_image_info() {
  local svc="$1"
  local cid
  cid="$(service_container_id "$svc")"
  if [[ -n "$cid" ]]; then
    docker inspect --format '{{.Config.Image}}|{{.Image}}' "$cid" 2>/dev/null || printf '|'
  else
    printf '|'
  fi
}

ensure_postgres_ready() {
  local cid
  cid="$(service_container_id postgres)"
  if [[ -z "$cid" ]]; then
    info "postgres 未运行，正在拉起 postgres..."
    dc up -d postgres >/dev/null
  fi
  local i=0
  while ((i < 40)); do
    if dc exec -T postgres pg_isready -U "$DB_USER" -d "$DB_NAME" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
    i=$((i + 1))
  done
  fail "等待 postgres 就绪超时"
}

wait_backend_ready() {
  local timeout_sec="${1:-180}"
  local elapsed=0
  info "等待 backend /api/readyz 就绪（最多 ${timeout_sec}s）..."
  while ((elapsed < timeout_sec)); do
    if dc exec -T backend python3 -c "import urllib.request; r=urllib.request.urlopen('http://127.0.0.1:8000/api/readyz', timeout=3); exit(0 if r.status == 200 else 1)" >/dev/null 2>&1; then
      ok "backend /api/readyz 已就绪"
      return 0
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  return 1
}

read_schema_migrations_json_array() {
  local lines
  lines="$(dc exec -T postgres psql -U "$DB_USER" -d "$DB_NAME" -Atc "SELECT version FROM schema_migrations ORDER BY applied_at ASC, version ASC;" 2>/dev/null || true)"
  local out="["
  local first=1
  local line
  while IFS= read -r line; do
    line="${line//$'\r'/}"
    [[ -z "$line" ]] && continue
    if ((first)); then
      first=0
    else
      out+=","
    fi
    out+="\"$(json_escape "$line")\""
  done <<< "$lines"
  out+="]"
  printf '%s' "$out"
}

cmd_backup() {
  resolve_db_creds
  ensure_postgres_ready

  local ts pies_ver out_path out_dir
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  pies_ver="$(detect_pies_version)"
  detect_git_meta

  if [[ -z "$BACKUP_OUT" ]]; then
    out_dir="${REPO_DIR}/backups"
    mkdir -p "$out_dir"
    out_path="${out_dir}/pies-backup-${ts}-${pies_ver}.tar.gz"
  elif [[ -d "$BACKUP_OUT" || "$BACKUP_OUT" == */ ]]; then
    out_dir="${BACKUP_OUT%/}"
    mkdir -p "$out_dir"
    out_path="${out_dir}/pies-backup-${ts}-${pies_ver}.tar.gz"
  else
    out_dir="$(dirname "$BACKUP_OUT")"
    mkdir -p "$out_dir"
    out_path="$BACKUP_OUT"
  fi

  local img_backend img_web img_jr
  img_backend="$(service_image_info backend)"
  img_web="$(service_image_info web)"
  img_jr="$(service_image_info job_runner)"

  local was_web_running=0 was_backend_running=0
  [[ -n "$(dc ps -q --status running web 2>/dev/null || true)" ]] && was_web_running=1
  [[ -n "$(dc ps -q --status running backend 2>/dev/null || true)" ]] && was_backend_running=1

  local to_restart=()
  if ((NO_RESTART == 0)); then
    ((was_backend_running)) && to_restart+=(backend)
    ((was_web_running)) && to_restart+=(web)
  fi

  local stage_dir pkg_dir
  stage_dir="$(make_tmp_dir)"
  pkg_dir="${stage_dir}/pies-backup"
  mkdir -p "${pkg_dir}/config"

  if ((was_web_running || was_backend_running)); then
    info "短停 web / backend 以冻结写入面，确保数据库与对象存储强一致..."
    RESTART_SERVICES_ON_EXIT=("${to_restart[@]}")
    dc stop web backend >/dev/null 2>&1 || true
  fi

  info "导出 PostgreSQL 逻辑快照 (pg_dump -Fc)..."
  dc exec -T postgres pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc --no-owner --no-acl > "${pkg_dir}/db.dump"
  [[ -s "${pkg_dir}/db.dump" ]] || fail "pg_dump 导出的 db.dump 为空"

  local mig_json
  mig_json="$(read_schema_migrations_json_array)"

  info "打包受管对象存储 (/data/objects)..."
  dc run --rm --no-deps -T --entrypoint sh backend -c 'mkdir -p /data/objects && tar -C /data -czf - objects' > "${pkg_dir}/objects.tar.gz"
  [[ -s "${pkg_dir}/objects.tar.gz" ]] || fail "objects.tar.gz 打包失败"

  local config_rel_files=()
  if [[ -f "$ENV_FILE" ]]; then
    cp "$ENV_FILE" "${pkg_dir}/config/.env"
    chmod 600 "${pkg_dir}/config/.env"
    config_rel_files+=("config/.env")
  fi
  local deploy_cfg
  deploy_cfg="$(read_env_var "PIES_DEPLOY_CONFIG_FILE" "")"
  if [[ -n "$deploy_cfg" && -f "$deploy_cfg" ]]; then
    cp "$deploy_cfg" "${pkg_dir}/config/pies.toml"
    chmod 600 "${pkg_dir}/config/pies.toml"
    config_rel_files+=("config/pies.toml")
  fi

  local files_json="{"
  local rel_list=("db.dump" "objects.tar.gz")
  if ((${#config_rel_files[@]} > 0)); then
    rel_list+=("${config_rel_files[@]}")
  fi
  local first=1 rel fhash fsize
  for rel in "${rel_list[@]}"; do
    fhash="$(sha256_file "${pkg_dir}/${rel}")"
    fsize="$(file_size_bytes "${pkg_dir}/${rel}")"
    if ((first)); then first=0; else files_json+=","; fi
    files_json+="\"$(json_escape "$rel")\":{\"sha256\":\"${fhash}\",\"size_bytes\":${fsize}}"
  done
  files_json+="}"

  local created_iso
  created_iso="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  cat > "${pkg_dir}/manifest.json" <<EOF
{
  "schema": "ies.ops-backup",
  "schema_version": "1.0.0",
  "created_at": "${created_iso}",
  "pies_version": "$(json_escape "$pies_ver")",
  "git_ref": "$(json_escape "$GIT_REF")",
  "git_commit": "$(json_escape "$GIT_COMMIT")",
  "db_name": "$(json_escape "$DB_NAME")",
  "schema_migrations": ${mig_json},
  "images": {
    "backend": {"name": "$(json_escape "${img_backend%%|*}")", "id": "$(json_escape "${img_backend#*|}")"},
    "web": {"name": "$(json_escape "${img_web%%|*}")", "id": "$(json_escape "${img_web#*|}")"},
    "job_runner": {"name": "$(json_escape "${img_jr%%|*}")", "id": "$(json_escape "${img_jr#*|}")"}
  },
  "files": ${files_json}
}
EOF

  local tmp_archive="${out_path}.tmp.$$"
  tar -C "$stage_dir" -czf "$tmp_archive" pies-backup
  chmod 600 "$tmp_archive"
  mv -f "$tmp_archive" "$out_path"

  local arc_sha arc_base
  arc_sha="$(sha256_file "$out_path")"
  arc_base="$(basename "$out_path")"
  printf '%s  %s\n' "$arc_sha" "$arc_base" > "${out_path}.sha256"
  chmod 600 "${out_path}.sha256"

  if ((${#to_restart[@]} > 0)); then
    info "恢复启动服务 (${to_restart[*]})..."
    dc up -d "${to_restart[@]}" >/dev/null
    RESTART_SERVICES_ON_EXIT=()
    if ((was_backend_running)); then
      wait_backend_ready 120 || warn "backend 尚未在 120s 内就绪，请检查 docker compose logs backend"
    fi
  else
    RESTART_SERVICES_ON_EXIT=()
  fi

  if [[ -n "$KEEP_COUNT" ]]; then
    [[ "$KEEP_COUNT" =~ ^[0-9]+$ ]] && ((KEEP_COUNT >= 1)) || fail "--keep 必须为正整数"
    local old_files
    old_files="$(ls -1t "${out_dir}"/pies-backup-*.tar.gz 2>/dev/null | tail -n +"$((KEEP_COUNT + 1))" || true)"
    if [[ -n "$old_files" ]]; then
      while IFS= read -r old_f; do
        [[ -z "$old_f" ]] && continue
        rm -f "$old_f" "${old_f}.sha256"
      done <<< "$old_files"
    fi
  fi

  ok "一致性备份完成：${out_path} (sha256=${arc_sha:0:16}...)"
  LAST_BACKUP_PATH="$out_path"
}

cmd_verify() {
  local archive="$1"
  [[ -f "$archive" ]] || fail "备份包不存在：${archive}"
  resolve_db_creds

  if [[ -f "${archive}.sha256" ]]; then
    local expected actual
    expected="$(awk '{print $1}' "${archive}.sha256" | head -n 1 | tr -d '[:space:]')"
    actual="$(sha256_file "$archive")"
    [[ "$expected" == "$actual" ]] || fail "归档伴生校验和不匹配：expected=${expected} actual=${actual}"
    info "伴生 .sha256 校验通过"
  fi

  local work_dir pkg_dir
  work_dir="$(make_tmp_dir)"
  tar -xzf "$archive" -C "$work_dir"
  pkg_dir="${work_dir}/pies-backup"
  [[ -f "${pkg_dir}/manifest.json" ]] || fail "备份包缺少 pies-backup/manifest.json"
  [[ -f "${pkg_dir}/db.dump" ]] || fail "备份包缺少 pies-backup/db.dump"
  [[ -f "${pkg_dir}/objects.tar.gz" ]] || fail "备份包缺少 pies-backup/objects.tar.gz"

  # 利用 backend 镜像内置 python3 严格解析 manifest.json 并核对逐文件 SHA-256 与大小
  dc run --rm --no-deps -T -v "${pkg_dir}:/verify_pkg:ro" --entrypoint python3 backend -c '
import hashlib, json, pathlib, sys
root = pathlib.Path("/verify_pkg")
manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
s, sv = manifest.get("schema"), manifest.get("schema_version")
if s != "ies.ops-backup" or sv != "1.0.0":
    sys.exit(f"Unsupported backup schema: {s}@{sv}")
files = manifest.get("files") or {}
for req in ("db.dump", "objects.tar.gz"):
    if req not in files:
        sys.exit(f"Missing required manifest entry: {req}")
for rel, meta in files.items():
    fp = (root / rel).resolve()
    if not fp.is_relative_to(root.resolve()) or not fp.is_file():
        sys.exit(f"Missing file listed in manifest: {rel}")
    h = hashlib.sha256(fp.read_bytes()).hexdigest()
    sz = fp.stat().st_size
    if h != meta.get("sha256") or sz != meta.get("size_bytes"):
        sys.exit(f"Checksum/size mismatch for {rel}: got {h} ({sz}B)")
pv = manifest.get("pies_version")
mc = len(manifest.get("schema_migrations") or [])
print(f"manifest ok: pies_version={pv} migrations={mc} files={len(files)}")
'

  # 校验 objects.tar.gz 归档可读
  tar -tzf "${pkg_dir}/objects.tar.gz" >/dev/null

  # 校验 db.dump 可被 PostgreSQL pg_restore 读取目录
  local pg_cid
  pg_cid="$(service_container_id postgres)"
  if [[ -n "$pg_cid" && -n "$(dc ps -q --status running postgres 2>/dev/null || true)" ]]; then
    dc exec -T postgres pg_restore --list < "${pkg_dir}/db.dump" >/dev/null
  else
    dc run --rm --no-deps -T --entrypoint pg_restore postgres --list < "${pkg_dir}/db.dump" >/dev/null
  fi

  ok "备份包校验通过：${archive}"
}

cmd_restore() {
  local archive="$1"
  [[ -f "$archive" ]] || fail "备份包不存在：${archive}"
  resolve_db_creds

  info "步骤 1/5：预校验备份包完整性..."
  cmd_verify "$archive"

  if ((ASSUME_YES == 0)); then
    printf '即将用 %s 覆盖当前 PostgreSQL 数据库与 /data/objects，是否继续？[y/N] ' "$archive"
    local ans=""
    read -r ans
    [[ "$ans" == "y" || "$ans" == "Y" || "$ans" == "yes" ]] || fail "用户取消恢复操作"
  fi

  ensure_postgres_ready

  if ((SKIP_SAFETY_BACKUP == 0)); then
    local has_tables
    has_tables="$(dc exec -T postgres psql -U "$DB_USER" -d "$DB_NAME" -Atc "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';" 2>/dev/null | tr -d '[:space:]' || echo 0)"
    if [[ "$has_tables" =~ ^[0-9]+$ ]] && ((has_tables > 0)); then
      local safety_ts safety_dir safety_file
      safety_ts="$(date -u +%Y%m%dT%H%M%SZ)"
      safety_dir="${REPO_DIR}/backups"
      mkdir -p "$safety_dir"
      safety_file="${safety_dir}/pre-restore-${safety_ts}.tar.gz"
      info "步骤 2/5：自动生成恢复前兜底快照 ${safety_file}..."
      local prev_out="$BACKUP_OUT" prev_keep="$KEEP_COUNT" prev_nr="$NO_RESTART"
      BACKUP_OUT="$safety_file"
      KEEP_COUNT=""
      NO_RESTART=1
      cmd_backup
      BACKUP_OUT="$prev_out"
      KEEP_COUNT="$prev_keep"
      NO_RESTART="$prev_nr"
    fi
  fi

  local work_dir pkg_dir
  work_dir="$(make_tmp_dir)"
  tar -xzf "$archive" -C "$work_dir"
  pkg_dir="${work_dir}/pies-backup"

  info "步骤 3/5：停止应用层写入容器并单事务还原 PostgreSQL..."
  RESTART_SERVICES_ON_EXIT=(job_runner backend web)
  dc stop web backend job_runner >/dev/null 2>&1 || true

  dc exec -T postgres psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 -c \
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${DB_NAME}' AND pid <> pg_backend_pid();" >/dev/null

  # 清空 public schema 并在单事务内恢复 pg_dump -Fc，保证非全即无
  dc exec -T postgres psql -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1 -c \
    "DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;" >/dev/null
  dc exec -T postgres pg_restore -U "$DB_USER" -d "$DB_NAME" --no-owner --no-acl --single-transaction < "${pkg_dir}/db.dump"

  info "步骤 4/5：原子替换 /data/objects 并清理临时阶段与 Redis 缓存..."
  dc run --rm --no-deps -T --entrypoint sh backend -c '
    set -eu
    tmp_dir="/data/objects.restoring.$$"
    prev_dir="/data/objects.prev.$$"
    rm -rf "$tmp_dir" "$prev_dir"
    mkdir -p "$tmp_dir"
    tar -C "$tmp_dir" -xzf -
    if [ ! -d "$tmp_dir/objects" ]; then
      echo "objects.tar.gz missing objects/ root directory" >&2
      rm -rf "$tmp_dir"
      exit 1
    fi
    if [ -d /data/objects ]; then
      mv /data/objects "$prev_dir"
    fi
    mv "$tmp_dir/objects" /data/objects
    rm -rf "$tmp_dir" "$prev_dir"
    if [ -d /data/stages ]; then
      find /data/stages -mindepth 1 -maxdepth 1 -exec rm -rf {} + 2>/dev/null || true
    fi
  ' < "${pkg_dir}/objects.tar.gz"

  if [[ -n "$(dc ps -q --status running redis 2>/dev/null || true)" ]]; then
    dc exec -T redis redis-cli FLUSHALL >/dev/null 2>&1 || true
  fi

  if ((RESTORE_ENV)) || [[ ! -f "$ENV_FILE" ]]; then
    if [[ -f "${pkg_dir}/config/.env" ]]; then
      cp "${pkg_dir}/config/.env" "$ENV_FILE"
      chmod 600 "$ENV_FILE"
      info "已恢复配置文件：${ENV_FILE}"
    fi
    if [[ -f "${pkg_dir}/config/pies.toml" ]]; then
      local deploy_cfg
      deploy_cfg="$(read_env_var "PIES_DEPLOY_CONFIG_FILE" "")"
      if [[ -n "$deploy_cfg" ]]; then
        mkdir -p "$(dirname "$deploy_cfg")"
        cp "${pkg_dir}/config/pies.toml" "$deploy_cfg"
        chmod 600 "$deploy_cfg"
        info "已恢复部署配置文件：${deploy_cfg}"
      fi
    fi
  fi

  info "步骤 5/5：重新拉起全栈并等待 /api/readyz 就绪..."
  dc up -d >/dev/null
  RESTART_SERVICES_ON_EXIT=()
  wait_backend_ready 180 || fail "恢复后 backend 未在 180s 内就绪，请检查 docker compose logs backend"

  ok "一致性恢复完成，应用已就绪"
}

cmd_upgrade() {
  require_cmd git
  resolve_db_creds
  ensure_postgres_ready

  if ((ALLOW_DIRTY == 0)); then
    if [[ -n "$(git -C "$REPO_DIR" status --porcelain)" ]]; then
      fail "仓库工作区存在未提交改动，请先提交/暂存或显式传入 --allow-dirty"
    fi
  fi

  local ts prev_ver prev_ref prev_commit
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  prev_ver="$(detect_pies_version)"
  detect_git_meta
  prev_ref="$GIT_REF"
  prev_commit="$GIT_COMMIT"

  # 1. 为现有运行镜像打本地回滚标签，供 rollback 免编译秒级回切
  local rb_backend="pies-rollback-${ts}-backend:local"
  local rb_web="pies-rollback-${ts}-web:local"
  local rb_jr="pies-rollback-${ts}-job_runner:local"
  local cur_backend_info cur_web_info cur_jr_info
  cur_backend_info="$(service_image_info backend)"
  cur_web_info="$(service_image_info web)"
  cur_jr_info="$(service_image_info job_runner)"
  local cur_backend_name="${cur_backend_info%%|*}" cur_backend_id="${cur_backend_info#*|}"
  local cur_web_name="${cur_web_info%%|*}" cur_web_id="${cur_web_info#*|}"
  local cur_jr_name="${cur_jr_info%%|*}" cur_jr_id="${cur_jr_info#*|}"

  [[ -n "$cur_backend_id" ]] && docker tag "$cur_backend_id" "$rb_backend" || rb_backend=""
  [[ -n "$cur_web_id" ]] && docker tag "$cur_web_id" "$rb_web" || rb_web=""
  [[ -n "$cur_jr_id" ]] && docker tag "$cur_jr_id" "$rb_jr" || rb_jr=""

  # 2. 升级前强制生成一致性快照
  local pre_dir="${REPO_DIR}/backups"
  mkdir -p "$pre_dir"
  local pre_backup="${pre_dir}/pre-upgrade-${ts}-${prev_ver}.tar.gz"
  info "升级前自动创建一致性快照：${pre_backup}"
  local prev_out="$BACKUP_OUT" prev_nr="$NO_RESTART"
  BACKUP_OUT="$pre_backup"
  NO_RESTART=0
  cmd_backup
  BACKUP_OUT="$prev_out"
  NO_RESTART="$prev_nr"

  # 3. 持久化 last-upgrade.json 供 rollback 读取
  local ops_dir="${REPO_DIR}/backups/state"
  mkdir -p "$ops_dir"
  local state_file="${ops_dir}/last-upgrade.json"
  cat > "$state_file" <<EOF
{
  "schema": "ies.ops-upgrade-state",
  "schema_version": "1.0.0",
  "recorded_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "prev_version": "$(json_escape "$prev_ver")",
  "prev_git_ref": "$(json_escape "$prev_ref")",
  "prev_git_commit": "$(json_escape "$prev_commit")",
  "pre_upgrade_backup": "$(json_escape "$pre_backup")",
  "target_tag": "$(json_escape "$UPGRADE_TAG")",
  "target_branch": "$(json_escape "$UPGRADE_BRANCH")",
  "rollback_images": {
    "backend": {"original": "$(json_escape "$cur_backend_name")", "tag": "$(json_escape "$rb_backend")"},
    "web": {"original": "$(json_escape "$cur_web_name")", "tag": "$(json_escape "$rb_web")"},
    "job_runner": {"original": "$(json_escape "$cur_jr_name")", "tag": "$(json_escape "$rb_jr")"}
  }
}
EOF
  chmod 600 "$state_file"

  # 4. 切换目标版本代码并重建拉起
  if [[ -n "$UPGRADE_TAG" ]]; then
    info "拉取并切换至发布标签 ${UPGRADE_TAG}..."
    git -C "$REPO_DIR" fetch --tags origin >/dev/null 2>&1 || true
    git -C "$REPO_DIR" checkout "tags/${UPGRADE_TAG}"
  elif [[ -n "$UPGRADE_BRANCH" ]]; then
    info "拉取并切换至分支 ${UPGRADE_BRANCH}..."
    git -C "$REPO_DIR" fetch origin "$UPGRADE_BRANCH" >/dev/null 2>&1 || true
    git -C "$REPO_DIR" checkout "$UPGRADE_BRANCH"
    git -C "$REPO_DIR" pull --ff-only origin "$UPGRADE_BRANCH" || true
  fi

  info "重建并启动目标版本容器栈..."
  local upgrade_ok=1
  if ! dc up -d --build; then
    upgrade_ok=0
  elif ! wait_backend_ready 240; then
    upgrade_ok=0
  fi

  if ((upgrade_ok == 0)); then
    if ((AUTO_ROLLBACK)); then
      warn "升级构建或就绪验收失败，按 --auto-rollback 自动执行回滚..."
      ASSUME_YES=1
      cmd_rollback "$pre_backup"
      fail "升级失败并已自动回滚至升级前状态 (${prev_ver} / ${prev_commit:0:8})"
    fi
    fail "升级构建或就绪验收失败！可执行一键回滚：bash scripts/pies-ops.sh rollback --yes"
  fi

  local new_ver
  new_ver="$(detect_pies_version)"
  ok "升级完成：${prev_ver} -> ${new_ver}（升级前快照保留于 ${pre_backup}）"
}

cmd_rollback() {
  local explicit_archive="${1:-}"
  local state_file="${REPO_DIR}/backups/state/last-upgrade.json"
  local archive="$explicit_archive"
  local prev_commit="" prev_ref=""
  local rb_backend="" orig_backend="" rb_web="" orig_web="" rb_jr="" orig_jr=""

  if [[ -f "$state_file" ]]; then
    local parsed
    parsed="$(dc run --rm --no-deps -T -v "${state_file}:/state.json:ro" --entrypoint python3 backend -c '
import json
d = json.load(open("/state.json", encoding="utf-8"))
rb = d.get("rollback_images") or {}
vals = [
    d.get("pre_upgrade_backup") or "",
    d.get("prev_git_commit") or "",
    d.get("prev_git_ref") or "",
    (rb.get("backend") or {}).get("tag") or "",
    (rb.get("backend") or {}).get("original") or "",
    (rb.get("web") or {}).get("tag") or "",
    (rb.get("web") or {}).get("original") or "",
    (rb.get("job_runner") or {}).get("tag") or "",
    (rb.get("job_runner") or {}).get("original") or "",
]
print("\n".join(vals))
' 2>/dev/null || true)"
    if [[ -n "$parsed" ]]; then
      mapfile -t _fields <<< "$parsed"
      [[ -z "$archive" ]] && archive="${_fields[0]:-}"
      prev_commit="${_fields[1]:-}"
      prev_ref="${_fields[2]:-}"
      rb_backend="${_fields[3]:-}"
      orig_backend="${_fields[4]:-}"
      rb_web="${_fields[5]:-}"
      orig_web="${_fields[6]:-}"
      rb_jr="${_fields[7]:-}"
      orig_jr="${_fields[8]:-}"
    fi
  fi

  [[ -n "$archive" && -f "$archive" ]] || fail "未找到可用的回滚备份包（请显式传入路径或先通过 upgrade 生成状态）"

  if ((ASSUME_YES == 0)); then
    printf '即将回滚至快照 %s（代码目标：%s），是否继续？[y/N] ' "$archive" "${prev_commit:-保持当前代码}"
    local ans=""
    read -r ans
    [[ "$ans" == "y" || "$ans" == "Y" || "$ans" == "yes" ]] || fail "用户取消回滚"
  fi

  if [[ -n "$prev_commit" ]] && command -v git >/dev/null 2>&1 && git -C "$REPO_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    info "切回升级前代码版本 (${prev_ref:-detached} @ ${prev_commit:0:8})..."
    local ref_sha=""
    if [[ -n "$prev_ref" && "$prev_ref" != "detached" ]]; then
      ref_sha="$(git -C "$REPO_DIR" rev-parse --verify "refs/heads/${prev_ref}" 2>/dev/null || true)"
    fi
    if [[ -n "$ref_sha" && "$ref_sha" == "$prev_commit" ]]; then
      git -C "$REPO_DIR" checkout "$prev_ref" >/dev/null 2>&1 || git -C "$REPO_DIR" checkout "$prev_commit"
    else
      git -C "$REPO_DIR" checkout --detach "$prev_commit"
    fi
  fi

  # 优先复用本地 pies-rollback-* 镜像标签实现免编译回切
  local reused_all=1
  if [[ -n "$rb_backend" && -n "$orig_backend" ]] && docker image inspect "$rb_backend" >/dev/null 2>&1; then
    docker tag "$rb_backend" "$orig_backend"
  else
    reused_all=0
  fi
  if [[ -n "$rb_web" && -n "$orig_web" ]] && docker image inspect "$rb_web" >/dev/null 2>&1; then
    docker tag "$rb_web" "$orig_web"
  else
    reused_all=0
  fi
  if [[ -n "$rb_jr" && -n "$orig_jr" ]] && docker image inspect "$rb_jr" >/dev/null 2>&1; then
    docker tag "$rb_jr" "$orig_jr"
  else
    reused_all=0
  fi

  if ((reused_all)); then
    info "已复用本地保留的升级前镜像，跳过重编译"
  else
    info "本地回滚镜像不完整，正在按回退后代码重新构建镜像..."
    dc build
  fi

  local prev_yes="$ASSUME_YES" prev_skip="$SKIP_SAFETY_BACKUP"
  ASSUME_YES=1
  SKIP_SAFETY_BACKUP=1
  cmd_restore "$archive"
  ASSUME_YES="$prev_yes"
  SKIP_SAFETY_BACKUP="$prev_skip"

  local restored_ver
  restored_ver="$(detect_pies_version)"
  ok "回滚完成，当前运行版本：${restored_ver}"
}

# 参数解析（允许全局选项出现在子命令前后）
while (($# > 0)); do
  case "$1" in
    --dir)
      [[ $# -ge 2 ]] || fail "--dir 需要路径参数"
      REPO_DIR="$2"; shift 2 ;;
    -p|--compose-project)
      [[ $# -ge 2 ]] || fail "$1 需要项目名"
      COMPOSE_PROJECT="$2"; shift 2 ;;
    -f|--compose-file)
      [[ $# -ge 2 ]] || fail "$1 需要文件路径"
      COMPOSE_FILES+=("$2"); shift 2 ;;
    --env-file)
      [[ $# -ge 2 ]] || fail "--env-file 需要文件路径"
      ENV_FILE="$2"; shift 2 ;;
    --out)
      [[ $# -ge 2 ]] || fail "--out 需要路径参数"
      BACKUP_OUT="$2"; shift 2 ;;
    --keep)
      [[ $# -ge 2 ]] || fail "--keep 需要正整数"
      KEEP_COUNT="$2"; shift 2 ;;
    --no-restart)
      NO_RESTART=1; shift ;;
    -y|--yes)
      ASSUME_YES=1; shift ;;
    --skip-safety-backup)
      SKIP_SAFETY_BACKUP=1; shift ;;
    --restore-env)
      RESTORE_ENV=1; shift ;;
    --tag)
      [[ $# -ge 2 ]] || fail "--tag 需要标签名"
      UPGRADE_TAG="$2"; shift 2 ;;
    --branch)
      [[ $# -ge 2 ]] || fail "--branch 需要分支名"
      UPGRADE_BRANCH="$2"; shift 2 ;;
    --mirror)
      [[ $# -ge 2 ]] || fail "--mirror 需要 cn 或 global"
      UPGRADE_MIRROR="$2"; shift 2 ;;
    --allow-dirty)
      ALLOW_DIRTY=1; shift ;;
    --auto-rollback)
      AUTO_ROLLBACK=1; shift ;;
    -h|--help)
      usage; exit 0 ;;
    backup|verify|restore|upgrade|rollback)
      if [[ -z "$SUBCMD" ]]; then
        SUBCMD="$1"
      else
        fail "重复的子命令：$1"
      fi
      shift ;;
    -*)
      fail "未知选项：$1（使用 --help 查看帮助）" ;;
    *)
      if [[ -z "$TARGET_ARCHIVE" ]]; then
        TARGET_ARCHIVE="$1"
      else
        fail "多余的位置参数：$1"
      fi
      shift ;;
  esac
done

[[ -n "$SUBCMD" ]] || { usage; exit 1; }
resolve_defaults

case "$SUBCMD" in
  backup)
    cmd_backup ;;
  verify)
    [[ -n "$TARGET_ARCHIVE" ]] || fail "verify 需要指定备份包路径"
    cmd_verify "$TARGET_ARCHIVE" ;;
  restore)
    [[ -n "$TARGET_ARCHIVE" ]] || fail "restore 需要指定备份包路径"
    cmd_restore "$TARGET_ARCHIVE" ;;
  upgrade)
    cmd_upgrade ;;
  rollback)
    cmd_rollback "$TARGET_ARCHIVE" ;;
esac
