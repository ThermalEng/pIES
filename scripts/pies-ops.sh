#!/usr/bin/env bash
# pIES 单机一键一致性备份、校验、恢复、升级与回滚运维工具（Linux / macOS，兼容 macOS Bash 3.2）
#
# 设计原则：
# - 宿主机零 Python / psql 客户端依赖，仅依赖 Docker / Docker Compose v2、tar、sha256sum/shasum。
# - backup / restore / upgrade 期间停止 web + backend 写入面（停写失败立即中止），保障 PostgreSQL 与 /data/objects 强一致；
#   restore 将清库与 pg_restore 导出 SQL 合并在单个 psql --single-transaction 事务内执行，任一步失败均回滚保留原库。
# - upgrade 同步打标保留 backend / web / job_runner 及已就绪插件镜像（pies-rollback-*），且切换期间不重新开放写入；
#   rollback 优先复用本地保留镜像秒级回切并恢复数据库与对象快照。
# - 备份包格式：ies.ops-backup@1.0.0（与 scripts/pies-ops.ps1 100% 跨平台互通）。

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
COMPOSE_PROJECT=""
COMPOSE_FILES=()
ENV_FILE=""
HOST_DEPLOY_CONFIG="${PIES_HOST_DEPLOY_CONFIG_FILE:-}"

SUBCMD=""
BACKUP_OUT=""
KEEP_COUNT=""
NO_RESTART=0
ASSUME_YES=0
SKIP_SAFETY_BACKUP=0
RESTORE_ENV=0
UPGRADE_TAG=""
UPGRADE_BRANCH=""
ALLOW_DIRTY=0
AUTO_ROLLBACK=0
TARGET_ARCHIVE=""

RESTART_SERVICES_ON_EXIT=()
TMP_DIRS_TO_CLEAN=()
VERIFY_KEEP_DIR=0
VERIFIED_PKG_DIR=""
LAST_BACKUP_PATH=""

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
  --env-file <文件>         指定宿主机 .env 文件路径（默认 <dir>/.env）
  --deploy-config <文件>    指定宿主机自定义 pies.toml 文件路径（也可通过环境变量 PIES_HOST_DEPLOY_CONFIG_FILE 指定）
  -h, --help                显示帮助

子命令：
  backup   [--out <目录|文件>] [--keep <N>] [--no-restart]
           短停 web+backend，生成强一致备份包（PostgreSQL + /data/objects + 宿主机配置 + 外部 .sha256）并自动拉起服务

  verify   <备份包.tar.gz>
           只读校验外部 .sha256、manifest.json 契约与必备文件清单、objects.tar.gz 及 pg_restore --list 可读性

  restore  <备份包.tar.gz> [--yes] [--skip-safety-backup] [--restore-env]
           校验后按需先还原配置并自动打 pre-restore 兜底快照，在单个 PostgreSQL 事务内清库并还原 db.dump、原子替换 /data/objects 并拉起全栈

  upgrade  [--tag <标签> | --branch <分支>] [--allow-dirty] [--auto-rollback]
           保留应用与全部就绪插件旧镜像标签 pies-rollback-*，停写备份（切换期间不重新开放写入），源码模式拉取代码重建，镜像模式预拉取并校验最低前置版本后切换验证 /api/readyz

  rollback [<备份包.tar.gz>] [--yes]
           读取最近一次 upgrade 记录，切回原提交（或恢复镜像版本 PIES_VERSION）、优先复用本地 pies-rollback-* 应用与插件镜像并恢复升级前快照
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

# 在父 shell 直接创建并登记临时目录，严禁在命令替换 $(...) 内调用
make_tmp_dir() {
  local var_name="$1"
  local d
  d="$(mktemp -d "${TMPDIR:-/tmp}/pies-ops.XXXXXX")"
  chmod 700 "$d"
  TMP_DIRS_TO_CLEAN+=("$d")
  printf -v "$var_name" '%s' "$d"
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

upsert_env_var() {
  local key="$1" val="$2"
  local file="$ENV_FILE"
  local tmp="${file}.tmp.$$"
  (
    umask 077
    if [[ -f "$file" ]] && grep -q "^${key}=" "$file"; then
      awk -v k="$key" -v v="$val" '
        BEGIN { replaced = 0 }
        {
          if (!replaced && index($0, k "=") == 1) {
            print k "=" v
            replaced = 1
          } else {
            print
          }
        }
      ' "$file" > "$tmp"
    else
      if [[ -f "$file" ]]; then
        awk '{ print }' "$file" > "$tmp"
      else
        : > "$tmp"
      fi
      printf '%s=%s\n' "$key" "$val" >> "$tmp"
    fi
    chmod 600 "$tmp" 2>/dev/null || true
    mv "$tmp" "$file"
    chmod 600 "$file" 2>/dev/null || true
  )
}

is_image_deployment() {
  if grep -qE '^[[:space:]]*build:' "${COMPOSE_FILES[0]}" 2>/dev/null; then
    return 1
  fi
  if [[ ! -f "${REPO_DIR}/backend/Dockerfile" ]]; then
    return 0
  fi
  if [[ -n "$(read_env_var "PIES_IMAGE_PREFIX" "")" ]]; then
    return 0
  fi
  return 1
}

semver_lt() {
  local a="${1#v}" b="${2#v}"
  a="${a%%-*}"; b="${b%%-*}"
  [[ "$a" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && "$b" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
  local a1 a2 a3 b1 b2 b3
  IFS='.' read -r a1 a2 a3 <<< "$a"
  IFS='.' read -r b1 b2 b3 <<< "$b"
  ((10#$a1 < 10#$b1)) && return 0
  ((10#$a1 > 10#$b1)) && return 1
  ((10#$a2 < 10#$b2)) && return 0
  ((10#$a2 > 10#$b2)) && return 1
  ((10#$a3 < 10#$b3)) && return 0
  return 1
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
  if [[ -z "$ver" ]]; then
    local img_ref=""
    img_ref="$(service_image_info backend | cut -d'|' -f1)"
    if [[ -n "$img_ref" ]]; then
      ver="$(docker inspect "$img_ref" --format '{{index .Config.Labels "org.opencontainers.image.version"}}' 2>/dev/null | tr -d '[:space:]' || true)"
      if [[ -z "$ver" ]]; then
        ver="$(docker inspect "$img_ref" --format '{{index .Config.Labels "fun.maopao.pies.release-tag"}}' 2>/dev/null | tr -d '[:space:]' || true)"
      fi
    fi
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

service_running() {
  local svc="$1"
  [[ -n "$(dc ps -q --status running "$svc" 2>/dev/null || true)" ]]
}

stop_running_services_strict() {
  local to_stop=()
  local svc
  for svc in "$@"; do
    if service_running "$svc"; then
      to_stop+=("$svc")
    fi
  done
  if ((${#to_stop[@]} > 0)); then
    dc stop "${to_stop[@]}" >/dev/null || fail "停止运行中服务失败：${to_stop[*]}"
  fi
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
  if ! service_running postgres; then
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

list_ready_plugin_images() {
  dc exec -T postgres psql -U "$DB_USER" -d "$DB_NAME" -Atc \
    "SELECT DISTINCT image_ref FROM local_artifacts WHERE install_status = 'ready' AND image_ref IS NOT NULL AND image_ref <> '' ORDER BY image_ref;" 2>/dev/null || true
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
  service_running web && was_web_running=1
  service_running backend && was_backend_running=1

  local to_restart=()
  if ((NO_RESTART == 0)); then
    ((was_backend_running)) && to_restart+=(backend)
    ((was_web_running)) && to_restart+=(web)
  fi

  local stage_dir="" pkg_dir
  make_tmp_dir stage_dir
  pkg_dir="${stage_dir}/pies-backup"
  mkdir -p "${pkg_dir}/config"

  if ((was_web_running || was_backend_running)); then
    info "短停 web / backend 以冻结写入面，确保数据库与对象存储强一致..."
    RESTART_SERVICES_ON_EXIT=("${to_restart[@]}")
    stop_running_services_strict web backend
  fi

  info "导出 PostgreSQL 逻辑快照 (pg_dump -Fc)..."
  dc exec -T postgres pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc --no-owner --no-acl > "${pkg_dir}/db.dump"
  [[ -s "${pkg_dir}/db.dump" ]] || fail "pg_dump 导出的 db.dump 为空"

  local mig_json
  mig_json="$(read_schema_migrations_json_array)"

  info "打包受管对象存储 (/data/objects)..."
  dc run --rm --no-deps -T --entrypoint sh backend -c 'mkdir -p /data/objects && tar -C /data -czf - objects' > "${pkg_dir}/objects.tar.gz"
  [[ -s "${pkg_dir}/objects.tar.gz" ]] || fail "objects.tar.gz 打包失败"

  local rel_list=("db.dump" "objects.tar.gz")
  if [[ -f "$ENV_FILE" ]]; then
    cp "$ENV_FILE" "${pkg_dir}/config/.env"
    chmod 600 "${pkg_dir}/config/.env"
    rel_list+=("config/.env")
  fi
  if [[ -n "$HOST_DEPLOY_CONFIG" ]]; then
    [[ -f "$HOST_DEPLOY_CONFIG" ]] || fail "指定的宿主机部署配置文件不存在：${HOST_DEPLOY_CONFIG}"
    cp "$HOST_DEPLOY_CONFIG" "${pkg_dir}/config/pies.toml"
    chmod 600 "${pkg_dir}/config/pies.toml"
    rel_list+=("config/pies.toml")
  fi

  local files_json="["
  local first=1 rel
  for rel in "${rel_list[@]}"; do
    if ((first)); then first=0; else files_json+=","; fi
    files_json+="\"$(json_escape "$rel")\""
  done
  files_json+="]"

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

  if [[ -f "${archive}.sha256" ]]; then
    local expected actual
    expected="$(awk '{print $1}' "${archive}.sha256" | head -n 1 | tr -d '[:space:]')"
    actual="$(sha256_file "$archive")"
    [[ "$expected" == "$actual" ]] || fail "归档伴生校验和不匹配：expected=${expected} actual=${actual}"
    info "伴生 .sha256 校验通过"
  fi

  local work_dir="" pkg_dir
  make_tmp_dir work_dir
  tar -xzf "$archive" -C "$work_dir"
  pkg_dir="${work_dir}/pies-backup"
  [[ -f "${pkg_dir}/manifest.json" ]] || fail "备份包缺少 pies-backup/manifest.json"
  [[ -f "${pkg_dir}/db.dump" ]] || fail "备份包缺少 pies-backup/db.dump"
  [[ -f "${pkg_dir}/objects.tar.gz" ]] || fail "备份包缺少 pies-backup/objects.tar.gz"

  dc run --rm --no-deps -T -v "${pkg_dir}:/verify_pkg:ro" --entrypoint python3 backend -c '
import json, pathlib, sys
root = pathlib.Path("/verify_pkg")
manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
s, sv = manifest.get("schema"), manifest.get("schema_version")
if s != "ies.ops-backup" or sv != "1.0.0":
    sys.exit(f"Unsupported backup schema: {s}@{sv}")
files = manifest.get("files")
if not isinstance(files, list) or not all(isinstance(x, str) and x.strip() for x in files):
    sys.exit("Invalid manifest files declaration: expected non-empty string array")
rel_list = files
for req in ("db.dump", "objects.tar.gz"):
    if req not in rel_list:
        sys.exit(f"Missing required manifest entry: {req}")
for rel in rel_list:
    fp = (root / rel).resolve()
    if not fp.is_relative_to(root.resolve()) or not fp.is_file():
        sys.exit(f"Missing file listed in manifest: {rel}")
pv = manifest.get("pies_version")
mc = len(manifest.get("schema_migrations") or [])
print(f"manifest ok: pies_version={pv} migrations={mc} files={len(rel_list)}")
'

  tar -tzf "${pkg_dir}/objects.tar.gz" >/dev/null

  if service_running postgres; then
    dc exec -T postgres pg_restore --list < "${pkg_dir}/db.dump" >/dev/null
  else
    dc run --rm --no-deps -T --entrypoint pg_restore postgres --list < "${pkg_dir}/db.dump" >/dev/null
  fi

  if ((VERIFY_KEEP_DIR)); then
    VERIFIED_PKG_DIR="$pkg_dir"
  fi
  ok "备份包校验通过：${archive}"
}

cmd_restore() {
  local archive="$1"
  [[ -f "$archive" ]] || fail "备份包不存在：${archive}"

  info "步骤 1/5：预校验备份包完整性..."
  VERIFY_KEEP_DIR=1
  VERIFIED_PKG_DIR=""
  cmd_verify "$archive"
  VERIFY_KEEP_DIR=0
  local pkg_dir="$VERIFIED_PKG_DIR"
  [[ -n "$pkg_dir" && -d "$pkg_dir" ]] || fail "内部错误：未获取到校验解压目录"

  if ((ASSUME_YES == 0)); then
    printf '即将用 %s 覆盖当前 PostgreSQL 数据库与 /data/objects，是否继续？[y/N] ' "$archive"
    local ans=""
    read -r ans
    [[ "$ans" == "y" || "$ans" == "Y" || "$ans" == "yes" ]] || fail "用户取消恢复操作"
  fi

  # 区分空目录首次恢复与已有实例恢复：
  # - 空目录（尚无 .env）：在启动 postgres 前还原 .env，避免用默认凭证建错空库；
  # - 已有实例（存在 .env）：先用原配置完成库探测与 pre-restore 兜底快照，再按 --restore-env 切换配置，避免兜底快照丢失原配置。
  local had_env_before=0
  [[ -f "$ENV_FILE" ]] && had_env_before=1
  if ((had_env_before == 0)); then
    if [[ -f "${pkg_dir}/config/.env" ]]; then
      cp "${pkg_dir}/config/.env" "$ENV_FILE"
      chmod 600 "$ENV_FILE"
      info "空目录恢复：已预先恢复配置文件 ${ENV_FILE}"
    fi
    if [[ -f "${pkg_dir}/config/pies.toml" ]]; then
      if [[ -n "$HOST_DEPLOY_CONFIG" ]]; then
        mkdir -p "$(dirname "$HOST_DEPLOY_CONFIG")"
        cp "${pkg_dir}/config/pies.toml" "$HOST_DEPLOY_CONFIG"
        chmod 600 "$HOST_DEPLOY_CONFIG"
        info "空目录恢复：已恢复宿主机部署配置文件 ${HOST_DEPLOY_CONFIG}"
      else
        warn "备份包包含 config/pies.toml，但未通过 --deploy-config 指定宿主机恢复目标路径，已跳过覆盖"
      fi
    fi
  fi

  resolve_db_creds
  ensure_postgres_ready

  if ((SKIP_SAFETY_BACKUP == 0)); then
    local has_tables
    has_tables="$(dc exec -T postgres psql -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1 -Atc "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';")" || fail "探测当前数据库表数量失败，已中止恢复以保护现有数据"
    has_tables="$(printf '%s' "$has_tables" | tr -d '[:space:]')"
    [[ "$has_tables" =~ ^[0-9]+$ ]] || fail "探测当前数据库表数量返回非法值：${has_tables}"
    if ((has_tables > 0)); then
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

  info "步骤 3/5：停止应用层写入容器并在单事务内清库还原 PostgreSQL..."
  RESTART_SERVICES_ON_EXIT=(job_runner backend web)
  stop_running_services_strict web backend job_runner

  dc exec -T postgres psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 -c \
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${DB_NAME}' AND pid <> pg_backend_pid();" >/dev/null

  # 将清库 DDL 与 pg_restore 展开 SQL 合并为单个文件，由单个 psql --single-transaction 事务原子执行：
  # 任一语句失败都会回滚 DROP SCHEMA public CASCADE，原库完好无损。
  local sql_file="${pkg_dir}/restore.sql"
  printf 'DROP SCHEMA IF EXISTS public CASCADE;\nCREATE SCHEMA public;\n' > "$sql_file"
  dc exec -T postgres pg_restore --no-owner --no-acl -f - < "${pkg_dir}/db.dump" >> "$sql_file"
  dc exec -T postgres psql -U "$DB_USER" -d "$DB_NAME" --single-transaction -v ON_ERROR_STOP=1 < "$sql_file" >/dev/null

  if ((had_env_before == 1 && RESTORE_ENV == 1)); then
    if [[ -f "${pkg_dir}/config/.env" ]]; then
      cp "${pkg_dir}/config/.env" "$ENV_FILE"
      chmod 600 "$ENV_FILE"
      info "已按 --restore-env 覆盖配置文件：${ENV_FILE}"
      resolve_db_creds
    fi
    if [[ -f "${pkg_dir}/config/pies.toml" ]]; then
      if [[ -n "$HOST_DEPLOY_CONFIG" ]]; then
        mkdir -p "$(dirname "$HOST_DEPLOY_CONFIG")"
        cp "${pkg_dir}/config/pies.toml" "$HOST_DEPLOY_CONFIG"
        chmod 600 "$HOST_DEPLOY_CONFIG"
        info "已按 --restore-env 覆盖宿主机部署配置文件：${HOST_DEPLOY_CONFIG}"
      else
        warn "备份包包含 config/pies.toml，但未通过 --deploy-config 指定宿主机恢复目标路径，已跳过覆盖"
      fi
    fi
  fi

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

  if service_running redis; then
    dc exec -T redis redis-cli FLUSHALL >/dev/null 2>&1 || true
  fi

  info "步骤 5/5：重新拉起全栈并等待 /api/readyz 就绪..."
  dc up -d >/dev/null
  RESTART_SERVICES_ON_EXIT=()
  wait_backend_ready 180 || fail "恢复后 backend 未在 180s 内就绪，请检查 docker compose logs backend"

  # 核查恢复后已就绪插件的容器镜像是否都在本机 Docker 中可用
  local missing_imgs=() img_ref
  while IFS= read -r img_ref; do
    img_ref="${img_ref//$'\r'/}"
    [[ -z "$img_ref" ]] && continue
    if ! docker image inspect "$img_ref" >/dev/null 2>&1; then
      missing_imgs+=("$img_ref")
    fi
  done <<< "$(list_ready_plugin_images)"
  if ((${#missing_imgs[@]} > 0)); then
    warn "检测到 ${#missing_imgs[@]} 个已就绪插件镜像缺失（常见于跨机恢复）：${missing_imgs[*]}；请重新导入/重建对应插件后再提交计算任务"
  fi

  ok "一致性恢复完成，应用已就绪"
}

cmd_upgrade() {
  local image_mode=0
  if is_image_deployment; then
    image_mode=1
  fi

  if ((image_mode)); then
    [[ -z "$UPGRADE_BRANCH" ]] || fail "预构建镜像部署模式不支持 --branch，请使用 --tag <vX.Y.Z|latest>"
    [[ -n "$UPGRADE_TAG" ]] || fail "预构建镜像部署模式请指定目标标签，例如：--tag v2.1.0"
  else
    require_cmd git
  fi

  resolve_db_creds
  ensure_postgres_ready

  if ((image_mode == 0 && ALLOW_DIRTY == 0)); then
    if [[ -n "$(git -C "$REPO_DIR" status --porcelain)" ]]; then
      fail "仓库工作区存在未提交改动，请先提交/暂存或显式传入 --allow-dirty"
    fi
  fi

  local ts ts_tag prev_ver prev_ref="" prev_commit="" prev_pies_version=""
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  ts_tag="$(date -u +%Y%m%d%H%M%S)"
  prev_ver="$(detect_pies_version)"
  prev_pies_version="$(read_env_var "PIES_VERSION" "latest")"
  if ((image_mode == 0)); then
    detect_git_meta
    prev_ref="$GIT_REF"
    prev_commit="$GIT_COMMIT"
  else
    # 在停服前先在线预拉取目标镜像，并校验最低前置版本契约 fun.maopao.pies.min-upgrade-from
    info "预拉取目标版本镜像 (${UPGRADE_TAG})..."
    PIES_VERSION="$UPGRADE_TAG" dc pull || fail "预拉取目标版本镜像失败：${UPGRADE_TAG}（当前运行服务未受影响）"

    local image_prefix target_backend_img min_upgrade_from=""
    image_prefix="$(read_env_var "PIES_IMAGE_PREFIX" "ghcr.io/thermaleng")"
    image_prefix="${image_prefix%/}"
    target_backend_img="${image_prefix}/pies-backend:${UPGRADE_TAG}"
    min_upgrade_from="$(docker inspect "$target_backend_img" --format '{{index .Config.Labels "fun.maopao.pies.min-upgrade-from"}}' 2>/dev/null | tr -d '[:space:]' || true)"
    if [[ -n "$min_upgrade_from" ]]; then
      local cur_semver="$prev_ver"
      if [[ "$cur_semver" == "unknown" && -n "$prev_pies_version" ]]; then
        local prev_img="${image_prefix}/pies-backend:${prev_pies_version}"
        cur_semver="$(docker inspect "$prev_img" --format '{{index .Config.Labels "org.opencontainers.image.version"}}' 2>/dev/null | tr -d '[:space:]' || true)"
        if [[ -z "$cur_semver" ]]; then
          cur_semver="$(docker inspect "$prev_img" --format '{{index .Config.Labels "fun.maopao.pies.release-tag"}}' 2>/dev/null | tr -d '[:space:]' || true)"
        fi
        if [[ -z "$cur_semver" && "$prev_pies_version" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]+)?$ ]]; then
          cur_semver="$prev_pies_version"
        fi
      fi
      local norm_cur="${cur_semver#v}"
      norm_cur="${norm_cur%%-*}"
      if [[ ! "$norm_cur" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        fail "无法识别当前运行版本（请先启动 backend 或在 .env 中锁定 PIES_VERSION），无法校验目标版本最低前置版本 (${min_upgrade_from})。"
      fi
      if semver_lt "$cur_semver" "$min_upgrade_from"; then
        fail "当前运行版本 (${cur_semver}) 低于目标版本 (${UPGRADE_TAG}) 要求的最低前置版本 (${min_upgrade_from})，禁止跨版本直跳；请先升级至 ${min_upgrade_from} 后再继续升级。"
      fi
    fi
  fi

  # 1. 为现有应用镜像和所有已就绪插件镜像打本地回滚标签（仓库名全小写，时间戳置于 tag 段）
  local rb_backend="pies-rollback-backend:${ts_tag}"
  local rb_web="pies-rollback-web:${ts_tag}"
  local rb_jr="pies-rollback-job-runner:${ts_tag}"
  local cur_backend_info cur_web_info cur_jr_info
  cur_backend_info="$(service_image_info backend)"
  cur_web_info="$(service_image_info web)"
  cur_jr_info="$(service_image_info job_runner)"
  local cur_backend_name="${cur_backend_info%%|*}" cur_backend_id="${cur_backend_info#*|}"
  local cur_web_name="${cur_web_info%%|*}" cur_web_id="${cur_web_info#*|}"
  local cur_jr_name="${cur_jr_info%%|*}" cur_jr_id="${cur_jr_info#*|}"

  if [[ -n "$cur_backend_id" ]]; then
    docker tag "$cur_backend_id" "$rb_backend" || fail "打标 backend 回滚镜像失败：${rb_backend}"
  else
    rb_backend=""
  fi
  if [[ -n "$cur_web_id" ]]; then
    docker tag "$cur_web_id" "$rb_web" || fail "打标 web 回滚镜像失败：${rb_web}"
  else
    rb_web=""
  fi
  if [[ -n "$cur_jr_id" ]]; then
    docker tag "$cur_jr_id" "$rb_jr" || fail "打标 job_runner 回滚镜像失败：${rb_jr}"
  else
    rb_jr=""
  fi

  local plugin_imgs_json="["
  local p_idx=0 p_first=1 p_img p_tag
  while IFS= read -r p_img; do
    p_img="${p_img//$'\r'/}"
    [[ -z "$p_img" ]] && continue
    if docker image inspect "$p_img" >/dev/null 2>&1; then
      p_idx=$((p_idx + 1))
      p_tag="pies-rollback-plugin-${p_idx}:${ts_tag}"
      docker tag "$p_img" "$p_tag" || fail "打标插件回滚镜像失败：${p_img} -> ${p_tag}"
      if ((p_first)); then p_first=0; else plugin_imgs_json+=","; fi
      plugin_imgs_json+="{\"original\":\"$(json_escape "$p_img")\",\"tag\":\"$(json_escape "$p_tag")\"}"
    fi
  done <<< "$(list_ready_plugin_images)"
  plugin_imgs_json+="]"
  info "已保留应用镜像与 ${p_idx} 个插件回滚镜像标签"

  # 2. 升级前停写备份，并保持 web+backend 停止直至新版本启动成功（切换窗口绝不重新开放写入）
  local pre_dir="${REPO_DIR}/backups"
  mkdir -p "$pre_dir"
  local pre_backup="${pre_dir}/pre-upgrade-${ts}-${prev_ver}.tar.gz"
  info "升级前停写并创建一致性快照（升级切换期间保持写入冻结）：${pre_backup}"
  local prev_out="$BACKUP_OUT" prev_nr="$NO_RESTART"
  BACKUP_OUT="$pre_backup"
  NO_RESTART=1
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
  "mode": "$( ((image_mode)) && printf 'image' || printf 'source' )",
  "recorded_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "prev_version": "$(json_escape "$prev_ver")",
  "prev_pies_version": "$(json_escape "$prev_pies_version")",
  "prev_git_ref": "$(json_escape "$prev_ref")",
  "prev_git_commit": "$(json_escape "$prev_commit")",
  "pre_upgrade_backup": "$(json_escape "$pre_backup")",
  "target_tag": "$(json_escape "$UPGRADE_TAG")",
  "target_branch": "$(json_escape "$UPGRADE_BRANCH")",
  "rollback_images": {
    "backend": {"original": "$(json_escape "$cur_backend_name")", "tag": "$(json_escape "$rb_backend")"},
    "web": {"original": "$(json_escape "$cur_web_name")", "tag": "$(json_escape "$rb_web")"},
    "job_runner": {"original": "$(json_escape "$cur_jr_name")", "tag": "$(json_escape "$rb_jr")"}
  },
  "rollback_plugin_images": ${plugin_imgs_json}
}
EOF
  chmod 600 "$state_file"

  # 4. 切换目标版本并启动验收
  local upgrade_ok=1
  if ((image_mode)); then
    local target_pinned="$UPGRADE_TAG"
    if [[ "$UPGRADE_TAG" == "latest" && -n "${target_backend_img:-}" ]]; then
      local detected_tag
      detected_tag="$(docker inspect "$target_backend_img" --format '{{index .Config.Labels "fun.maopao.pies.release-tag"}}' 2>/dev/null | tr -d '[:space:]' || true)"
      if [[ "$detected_tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]+)?$ ]]; then
        if [[ -n "${image_prefix:-}" ]]; then
          for svc_img in pies-backend pies-web pies-job-runner pies-plugin-base; do
            docker tag "${image_prefix%/}/${svc_img}:latest" "${image_prefix%/}/${svc_img}:${detected_tag}" 2>/dev/null || true
          done
        fi
        target_pinned="$detected_tag"
      fi
    fi
    upsert_env_var "PIES_VERSION" "$target_pinned"
    export PIES_VERSION="$target_pinned"
    info "切换 PIES_VERSION=${target_pinned} 并重启目标版本容器栈..."
    if ! dc up -d --remove-orphans; then
      upgrade_ok=0
    elif ! wait_backend_ready 240; then
      upgrade_ok=0
    fi
  else
    if [[ -n "$UPGRADE_TAG" ]]; then
      info "拉取并切换至发布标签 ${UPGRADE_TAG}..."
      if ! git -C "$REPO_DIR" fetch --tags origin || ! git -C "$REPO_DIR" checkout "tags/${UPGRADE_TAG}"; then
        upgrade_ok=0
      fi
    elif [[ -n "$UPGRADE_BRANCH" ]]; then
      info "拉取并切换至分支 ${UPGRADE_BRANCH}..."
      if ! git -C "$REPO_DIR" fetch origin "$UPGRADE_BRANCH" || ! git -C "$REPO_DIR" checkout "$UPGRADE_BRANCH" || ! git -C "$REPO_DIR" pull --ff-only origin "$UPGRADE_BRANCH"; then
        upgrade_ok=0
      fi
    fi

    if ((upgrade_ok)); then
      info "重建并启动目标版本容器栈..."
      if ! dc up -d --build; then
        upgrade_ok=0
      elif ! wait_backend_ready 240; then
        upgrade_ok=0
      fi
    fi
  fi

  if ((upgrade_ok == 0)); then
    if ((AUTO_ROLLBACK)); then
      warn "升级失败，按 --auto-rollback 自动回滚至升级前状态（切换期间无新写入丢失）..."
      ASSUME_YES=1
      cmd_rollback "$pre_backup"
      local rollback_desc="${prev_ver} / ${prev_commit:0:8}"
      if ((image_mode)); then
        rollback_desc="${prev_ver} / ${prev_pies_version:-latest}"
      fi
      fail "升级失败并已自动回滚至升级前状态 (${rollback_desc})"
    fi
    fail "升级失败（web/backend 已保持暂停或未就绪，写入面未被污染）；请执行一键回滚：bash scripts/pies-ops.sh rollback --yes"
  fi

  local new_ver
  new_ver="$(detect_pies_version)"
  ok "升级完成：${prev_ver} -> ${new_ver}（升级前快照保留于 ${pre_backup}）"
}

cmd_rollback() {
  local explicit_archive="${1:-}"
  local state_file="${REPO_DIR}/backups/state/last-upgrade.json"
  local archive="$explicit_archive"
  local state_mode="" prev_pies_version=""
  local prev_commit="" prev_ref=""
  local rb_backend="" orig_backend="" rb_web="" orig_web="" rb_jr="" orig_jr=""
  local plugin_pairs=()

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
    d.get("mode") or "",
    d.get("prev_pies_version") or "",
]
for v in vals:
    print(v)
for item in (d.get("rollback_plugin_images") or []):
    orig = item.get("original") or ""
    tag = item.get("tag") or ""
    if orig and tag:
        print(f"PLUGIN|{orig}|{tag}")
' 2>/dev/null || true)"
    if [[ -n "$parsed" ]]; then
      local idx=0 line
      while IFS= read -r line; do
        line="${line//$'\r'/}"
        case "$idx" in
          0) [[ -z "$archive" ]] && archive="$line" ;;
          1) prev_commit="$line" ;;
          2) prev_ref="$line" ;;
          3) rb_backend="$line" ;;
          4) orig_backend="$line" ;;
          5) rb_web="$line" ;;
          6) orig_web="$line" ;;
          7) rb_jr="$line" ;;
          8) orig_jr="$line" ;;
          9) state_mode="$line" ;;
          10) prev_pies_version="$line" ;;
          *)
            if [[ "$line" == PLUGIN\|* ]]; then
              plugin_pairs+=("${line#PLUGIN|}")
            fi
            ;;
        esac
        idx=$((idx + 1))
      done <<< "$parsed"
    fi
  fi

  [[ -n "$archive" && -f "$archive" ]] || fail "未找到可用的回滚备份包（请显式传入路径或先通过 upgrade 生成状态）"

  local rollback_image_mode=0
  if [[ "$state_mode" == "image" ]] || is_image_deployment; then
    rollback_image_mode=1
  fi

  if ((ASSUME_YES == 0)); then
    local target_desc="${prev_commit:-保持当前代码}"
    if ((rollback_image_mode)) && [[ -n "$prev_pies_version" ]]; then
      target_desc="PIES_VERSION=${prev_pies_version}"
    fi
    printf '即将回滚至快照 %s（目标：%s），是否继续？[y/N] ' "$archive" "$target_desc"
    local ans=""
    read -r ans
    [[ "$ans" == "y" || "$ans" == "Y" || "$ans" == "yes" ]] || fail "用户取消回滚"
  fi

  if ((rollback_image_mode)); then
    if [[ -n "$prev_pies_version" ]]; then
      info "恢复 .env 中 PIES_VERSION=${prev_pies_version}..."
      upsert_env_var "PIES_VERSION" "$prev_pies_version"
      export PIES_VERSION="$prev_pies_version"
    fi
  elif [[ -n "$prev_commit" ]] && command -v git >/dev/null 2>&1 && git -C "$REPO_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    info "切回升级前代码版本 (${prev_ref:-detached} @ ${prev_commit:0:8})..."
    local ref_sha=""
    if [[ -n "$prev_ref" && "$prev_ref" != "detached" ]]; then
      ref_sha="$(git -C "$REPO_DIR" rev-parse --verify "refs/heads/${prev_ref}" 2>/dev/null || true)"
    fi
    if [[ -n "$ref_sha" && "$ref_sha" == "$prev_commit" ]]; then
      git -C "$REPO_DIR" checkout "$prev_ref" >/dev/null 2>&1 || git -C "$REPO_DIR" checkout --detach "$prev_commit"
    else
      git -C "$REPO_DIR" checkout --detach "$prev_commit"
    fi
  fi

  # 1. 优先复用本地保留的升级前应用镜像
  local reused_all=1
  if [[ -n "$rb_backend" && -n "$orig_backend" ]] && docker image inspect "$rb_backend" >/dev/null 2>&1; then
    docker tag "$rb_backend" "$orig_backend" || fail "还原 backend 回滚镜像标签失败：${rb_backend} -> ${orig_backend}"
  else
    reused_all=0
  fi
  if [[ -n "$rb_web" && -n "$orig_web" ]] && docker image inspect "$rb_web" >/dev/null 2>&1; then
    docker tag "$rb_web" "$orig_web" || fail "还原 web 回滚镜像标签失败：${rb_web} -> ${orig_web}"
  else
    reused_all=0
  fi
  if [[ -n "$rb_jr" && -n "$orig_jr" ]] && docker image inspect "$rb_jr" >/dev/null 2>&1; then
    docker tag "$rb_jr" "$orig_jr" || fail "还原 job_runner 回滚镜像标签失败：${rb_jr} -> ${orig_jr}"
  else
    reused_all=0
  fi

  # 2. 还原升级前保留的插件镜像标签，确保回滚后所有已就绪插件立即可执行求解
  local restored_plugins=0 pair p_orig p_tag
  if ((${#plugin_pairs[@]} > 0)); then
    for pair in "${plugin_pairs[@]}"; do
      p_orig="${pair%%|*}"
      p_tag="${pair#*|}"
      if [[ -n "$p_orig" && -n "$p_tag" ]] && docker image inspect "$p_tag" >/dev/null 2>&1; then
        docker tag "$p_tag" "$p_orig" || fail "还原插件回滚镜像标签失败：${p_tag} -> ${p_orig}"
        restored_plugins=$((restored_plugins + 1))
      fi
    done
  fi

  if ((reused_all)); then
    info "已复用本地保留的升级前应用镜像与 ${restored_plugins} 个插件镜像，跳过重编译"
  elif ((rollback_image_mode)); then
    info "本地回滚应用镜像不完整，正在按 PIES_VERSION=${prev_pies_version:-latest} 重新拉取镜像（已还原 ${restored_plugins} 个插件镜像）..."
    dc pull
  else
    info "本地回滚应用镜像不完整，正在按回退后代码重新构建镜像（已还原 ${restored_plugins} 个插件镜像）..."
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
    --deploy-config)
      [[ $# -ge 2 ]] || fail "--deploy-config 需要宿主机文件路径"
      HOST_DEPLOY_CONFIG="$2"; shift 2 ;;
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
