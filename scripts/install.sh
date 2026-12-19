#!/usr/bin/env bash
# pIES 一键安装与启动脚本（Linux / macOS，前提：已安装并启动 Docker 与 Docker Compose v2）
#
# 远程一键安装（中国大陆，推荐，通过 EdgeOne + Gitee + 国内源加速）：
#   curl -fsSL https://pies.maopao.fun/scripts/install.sh | PIES_MIRROR=cn bash
#
# 远程一键安装（国际 / GitHub 官方源）：
#   curl -fsSL https://pies.maopao.fun/scripts/install.sh | bash
#
# 自定义端口远程安装：
#   curl -fsSL https://pies.maopao.fun/scripts/install.sh | PIES_MIRROR=cn PIES_PORT=8081 bash
#
# 本地运行（已下载/克隆仓库后）：
#   bash scripts/install.sh [--mirror cn|global] [--port 8081] [--dir ./pIES]
#
# 端口优先级：--port 参数 > 环境变量 PIES_PORT > 已有 .env 中 PIES_PORT > 默认 8080

set -euo pipefail

ENV_MIRROR_RAW="${PIES_MIRROR:-}"
CLI_MIRROR=""
ENV_REPO_URL="${PIES_REPO_URL:-}"
CLI_REPO_URL=""
ENV_ARCHIVE_BASE="${PIES_ARCHIVE_BASE:-}"
ENV_BRANCH="${PIES_BRANCH:-}"
CLI_BRANCH=""
ENV_TAG="${PIES_TAG:-${PIES_REF:-}}"
CLI_TAG=""
INSTALL_DIR="${PIES_INSTALL_DIR:-}"
ENV_PORT_RAW="${PIES_PORT:-}"
CLI_PORT=""
WAIT_READY=1

info()  { printf '\033[1;34m[pIES]\033[0m %s\n' "$*"; }
ok()    { printf '\033[1;32m[完成]\033[0m %s\n' "$*"; }
warn()  { printf '\033[1;33m[提示]\033[0m %s\n' "$*"; }
fail()  { printf '\033[1;31m[错误]\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
pIES 一键安装脚本（Linux / macOS）

用法：
  bash scripts/install.sh [选项]

选项：
  --mirror <cn|global>  指定下载与构建镜像配置（cn=中国大陆加速源；global=国际官方源，默认 global）
  --dir <路径>          指定安装目录（默认 ./pIES；若已在项目目录内则直接使用当前目录）
  --port <端口>         指定 Web 访问端口（优先级高于环境变量 PIES_PORT 与已有 .env，默认 8080）
  --branch <分支>       指定代码分支（如 master；指定后覆盖默认正式标签 v2.0.0）
  --tag <标签>          指定正式发布版本标签（默认 v2.0.0；优先于 --branch）
  --repo <URL>          指定 Git 仓库地址
  --no-wait             拉起容器后立即返回，不等待首次初始化就绪
  -h, --help            显示本帮助
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mirror)  [[ $# -ge 2 ]] || fail "--mirror 需要指定 cn 或 global"; CLI_MIRROR="$2"; shift 2 ;;
    --dir)     [[ $# -ge 2 ]] || fail "--dir 需要指定路径"; INSTALL_DIR="$2"; shift 2 ;;
    --port)    [[ $# -ge 2 ]] || fail "--port 需要指定端口号"; CLI_PORT="$2"; shift 2 ;;
    --branch)  [[ $# -ge 2 ]] || fail "--branch 需要指定分支名"; CLI_BRANCH="$2"; shift 2 ;;
    --tag|--ref) [[ $# -ge 2 ]] || fail "$1 需要指定标签或引用名"; CLI_TAG="$2"; shift 2 ;;
    --repo)    [[ $# -ge 2 ]] || fail "--repo 需要指定仓库地址"; CLI_REPO_URL="$2"; shift 2 ;;
    --no-wait) WAIT_READY=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) fail "未知参数：$1（使用 --help 查看用法）" ;;
  esac
done

normalize_mirror() {
  local raw="$1"
  raw="$(printf '%s' "$raw" | tr '[:upper:]' '[:lower:]')"
  case "$raw" in
    "" ) echo "" ;;
    cn|china|zh|mainland) echo "cn" ;;
    global|intl|international|github|official) echo "global" ;;
    *) fail "不支持的镜像源模式：$1（可选值：cn 或 global）" ;;
  esac
}

normalize_registry_prefix() {
  local reg="$1"
  if [[ -n "$reg" && "${reg: -1}" != "/" ]]; then
    printf '%s/' "$reg"
  else
    printf '%s' "$reg"
  fi
}

MIRROR_EXPLICIT=0
MIRROR="global"
if [[ -n "$CLI_MIRROR" ]]; then
  MIRROR="$(normalize_mirror "$CLI_MIRROR")"
  MIRROR_EXPLICIT=1
elif [[ -n "$ENV_MIRROR_RAW" ]]; then
  MIRROR="$(normalize_mirror "$ENV_MIRROR_RAW")"
  MIRROR_EXPLICIT=1
fi

REF_KIND="branch"
if [[ -n "$CLI_TAG" ]]; then
  REF="$CLI_TAG"
  REF_KIND="tag"
elif [[ -n "$CLI_BRANCH" ]]; then
  REF="$CLI_BRANCH"
  REF_KIND="branch"
elif [[ -n "$ENV_TAG" ]]; then
  REF="$ENV_TAG"
  REF_KIND="tag"
elif [[ -n "$ENV_BRANCH" ]]; then
  REF="$ENV_BRANCH"
  REF_KIND="branch"
else
  REF="v2.0.0"
  REF_KIND="tag"
fi

CN_DOCKER_REGISTRY_PRIMARY="docker.m.daocloud.io/library/"
CN_DOCKER_REGISTRY_BACKUP="docker.1ms.run/library/"
CN_PIP_INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"
CN_NPM_REGISTRY="https://registry.npmmirror.com"
CN_DEBIAN_MIRROR="https://mirrors.tuna.tsinghua.edu.cn"

if [[ "$REF_KIND" == "tag" ]]; then
  GITHUB_ARCHIVE_BASE="https://github.com/ThermalEng/pIES/archive/refs/tags"
else
  GITHUB_ARCHIVE_BASE="https://github.com/ThermalEng/pIES/archive/refs/heads"
fi
GITEE_ARCHIVE_BASE="https://gitee.com/ThermalEng/pIES/repository/archive"

if [[ "$MIRROR" == "cn" ]]; then
  DEFAULT_REPO_URL="https://gitee.com/ThermalEng/pIES.git"
  FALLBACK_REPO_URL="https://github.com/ThermalEng/pIES.git"
  DEFAULT_ARCHIVE_BASE="$GITEE_ARCHIVE_BASE"
  FALLBACK_ARCHIVE_BASE="$GITHUB_ARCHIVE_BASE"
  PROFILE_DOCKER_REGISTRY="$CN_DOCKER_REGISTRY_PRIMARY"
  PROFILE_PIP_INDEX_URL="$CN_PIP_INDEX_URL"
  PROFILE_NPM_REGISTRY="$CN_NPM_REGISTRY"
  PROFILE_DEBIAN_MIRROR="$CN_DEBIAN_MIRROR"
else
  DEFAULT_REPO_URL="https://github.com/ThermalEng/pIES.git"
  FALLBACK_REPO_URL="https://gitee.com/ThermalEng/pIES.git"
  DEFAULT_ARCHIVE_BASE="$GITHUB_ARCHIVE_BASE"
  FALLBACK_ARCHIVE_BASE="$GITEE_ARCHIVE_BASE"
  PROFILE_DOCKER_REGISTRY=""
  PROFILE_PIP_INDEX_URL=""
  PROFILE_NPM_REGISTRY=""
  PROFILE_DEBIAN_MIRROR=""
fi

USER_SET_REPO=0
[[ -n "$CLI_REPO_URL" || -n "$ENV_REPO_URL" ]] && USER_SET_REPO=1
USER_SET_ARCHIVE=0
[[ -n "$ENV_ARCHIVE_BASE" ]] && USER_SET_ARCHIVE=1
USER_SET_DOCKER_REGISTRY=0
[[ -n "${PIES_DOCKER_REGISTRY+x}" ]] && USER_SET_DOCKER_REGISTRY=1

REPO_URL="${CLI_REPO_URL:-${ENV_REPO_URL:-$DEFAULT_REPO_URL}}"
ARCHIVE_BASE="${ENV_ARCHIVE_BASE:-$DEFAULT_ARCHIVE_BASE}"

validate_port() {
  local p="$1"
  if ! [[ "$p" =~ ^[0-9]+$ ]] || (( p < 1 || p > 65535 )); then
    fail "端口号无效：$p（请填写 1~65535 之间的整数）"
  fi
}

[[ -z "$CLI_PORT" ]] || validate_port "$CLI_PORT"
[[ -z "$ENV_PORT_RAW" ]] || validate_port "$ENV_PORT_RAW"

is_pies_repo() {
  local d="$1"
  [[ -f "$d/docker-compose.yml" && -f "$d/backend/Dockerfile" && -f "$d/frontend/Dockerfile" ]]
}

random_hex() {
  local bytes="${1:-24}"
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex "$bytes"
  elif [[ -r /dev/urandom ]] && command -v od >/dev/null 2>&1; then
    od -An -N "$bytes" -tx1 /dev/urandom | tr -d ' \n'
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c "import secrets; print(secrets.token_hex($bytes))"
  else
    date +%s%N | sha256sum | cut -c1-$((bytes * 2))
  fi
}

get_env_value() {
  local file="$1" key="$2"
  [[ -f "$file" ]] || return 0
  awk -F= -v k="$key" '$1 == k { sub(/^[^=]*=/, ""); print; exit }' "$file" | tr -d '\r'
}

upsert_env_value() {
  local file="$1" key="$2" val="$3"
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

http_readyz() {
  local url="http://127.0.0.1:${PORT}/api/readyz"
  if command -v curl >/dev/null 2>&1; then
    curl -fsS --max-time 3 "$url" >/dev/null 2>&1
  elif command -v wget >/dev/null 2>&1; then
    wget -q -T 3 -O /dev/null "$url" >/dev/null 2>&1
  else
    docker compose exec -T backend python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/readyz', timeout=3)" >/dev/null 2>&1
  fi
}

run_with_timeout() {
  local secs="$1"
  shift
  if command -v timeout >/dev/null 2>&1; then
    timeout "$secs" "$@"
  elif command -v perl >/dev/null 2>&1; then
    perl -e 'my $t = shift; alarm $t; exec @ARGV or exit 127;' "$secs" "$@"
  else
    "$@"
  fi
}

clone_pies_repo() {
  local repo_url="$1" ref="$2" dest="$3"
  rm -rf "$dest"
  GIT_TERMINAL_PROMPT=0 git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=15 \
    clone --depth 1 --branch "$ref" "$repo_url" "$dest"
}

download_and_extract_archive() {
  local archive_base="$1" ref="$2" dest="$3"
  local archive_url="${archive_base%/}/${ref}.tar.gz"
  local tmp_dir extracted_dir
  tmp_dir="$(mktemp -d)"
  info "正在下载 $archive_url ..."
  if command -v curl >/dev/null 2>&1; then
    if ! curl -fsSL --connect-timeout 10 --max-time 90 "$archive_url" -o "$tmp_dir/pies.tar.gz"; then
      rm -rf "$tmp_dir"
      return 1
    fi
  elif command -v wget >/dev/null 2>&1; then
    if ! wget -q --timeout=15 --tries=2 -O "$tmp_dir/pies.tar.gz" "$archive_url"; then
      rm -rf "$tmp_dir"
      return 1
    fi
  else
    rm -rf "$tmp_dir"
    fail "未找到 git、curl 或 wget，无法自动下载项目代码。"
  fi
  if ! tar -xzf "$tmp_dir/pies.tar.gz" -C "$tmp_dir"; then
    rm -rf "$tmp_dir"
    return 1
  fi
  extracted_dir="$(find "$tmp_dir" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  if [[ -z "$extracted_dir" ]]; then
    rm -rf "$tmp_dir"
    return 1
  fi
  rm -rf "$dest"
  mkdir -p "$dest"
  cp -a "$extracted_dir"/. "$dest"/
  rm -rf "$tmp_dir"
  return 0
}

probe_docker_registry() {
  local reg="$1"
  local probe_img="${reg}redis:7-alpine"
  if docker image inspect "$probe_img" >/dev/null 2>&1; then
    return 0
  fi
  run_with_timeout 45 docker pull "$probe_img" >/dev/null 2>&1
}

resolve_working_docker_registry() {
  local initial="$1"
  local candidates=()
  local cand dup existing
  local ordered=()

  if [[ "$MIRROR" == "cn" || -n "$initial" ]]; then
    ordered=("$initial" "$CN_DOCKER_REGISTRY_PRIMARY" "$CN_DOCKER_REGISTRY_BACKUP" "")
  else
    ordered=("" "$CN_DOCKER_REGISTRY_PRIMARY" "$CN_DOCKER_REGISTRY_BACKUP")
  fi

  for cand in "${ordered[@]}"; do
    dup=0
    for existing in "${candidates[@]+"${candidates[@]}"}"; do
      if [[ "$existing" == "$cand" ]]; then
        dup=1
        break
      fi
    done
    [[ "$dup" -eq 0 ]] && candidates+=("$cand")
  done

  local idx=0
  local label
  for cand in "${candidates[@]}"; do
    label="${cand:-Docker Hub 官方源}"
    if [[ "$idx" -eq 0 ]]; then
      info "校验 Docker 基础镜像源连通性（${label}）..."
    else
      warn "主 Docker 镜像源不可达，正在自动尝试备用源（${label}）..."
    fi
    if probe_docker_registry "$cand"; then
      RESOLVED_DOCKER_REGISTRY="$cand"
      if [[ "$idx" -gt 0 ]]; then
        DOCKER_REGISTRY_FALLBACK=1
        ok "已自动切换至可用 Docker 镜像源：${label}"
      fi
      return 0
    fi
    idx=$(( idx + 1 ))
  done
  return 1
}

echo ""
echo "=========================================="
echo "  pIES 综合能源系统规划平台 · 一键安装"
echo "=========================================="
echo ""

# 1. 检查 Docker 与 Docker Compose v2
info "1/5 检查 Docker 环境..."
if ! command -v docker >/dev/null 2>&1; then
  fail "未检测到 docker 命令。请先安装 Docker（https://docs.docker.com/engine/install/）后重试。"
fi

if ! docker info >/dev/null 2>&1; then
  fail "Docker 服务未运行，或当前用户无权访问 Docker。
  请尝试：
    1) 启动服务：sudo systemctl start docker
    2) 若提示权限不足：将当前用户加入 docker 组（sudo usermod -aG docker \$USER 后重新登录），或使用 sudo 运行本脚本。"
fi

if ! docker compose version >/dev/null 2>&1; then
  fail "未检测到 Docker Compose v2 插件（docker compose）。请升级 Docker 或安装 docker-compose-plugin 后重试。"
fi
ok "Docker 与 Docker Compose 环境正常。"

# 2. 确定或获取项目目录
info "2/5 准备 pIES 项目文件..."
if [[ -z "$INSTALL_DIR" ]]; then
  SCRIPT_SOURCE="${BASH_SOURCE[0]:-}"
  if [[ -n "$SCRIPT_SOURCE" && -f "$SCRIPT_SOURCE" ]]; then
    SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_SOURCE")" && pwd)"
    REPO_CANDIDATE="$(cd "$SCRIPT_DIR/.." && pwd)"
    if is_pies_repo "$REPO_CANDIDATE"; then
      INSTALL_DIR="$REPO_CANDIDATE"
    fi
  fi
fi

if [[ -z "$INSTALL_DIR" ]]; then
  if is_pies_repo "$(pwd)"; then
    INSTALL_DIR="$(pwd)"
  else
    INSTALL_DIR="$(pwd)/pIES"
  fi
fi

if is_pies_repo "$INSTALL_DIR"; then
  ok "已定位本地 pIES 目录：$INSTALL_DIR"
else
  if [[ -e "$INSTALL_DIR" ]] && [[ -n "$(ls -A "$INSTALL_DIR" 2>/dev/null || true)" ]]; then
    fail "目标目录 $INSTALL_DIR 已存在且非空，且不是 pIES 项目目录。请通过 --dir 指定其他目录。"
  fi
  mkdir -p "$(dirname "$INSTALL_DIR")"
  if command -v git >/dev/null 2>&1; then
    if [[ "$MIRROR" == "cn" ]]; then
      info "正在从国内镜像下载 pIES（引用：$REF，源：$REPO_URL）到 $INSTALL_DIR ..."
    else
      info "正在下载 pIES（引用：$REF，源：$REPO_URL）到 $INSTALL_DIR ..."
    fi
    if ! clone_pies_repo "$REPO_URL" "$REF" "$INSTALL_DIR"; then
      if [[ "$USER_SET_REPO" -eq 0 && -n "$FALLBACK_REPO_URL" && "$FALLBACK_REPO_URL" != "$REPO_URL" ]]; then
        warn "主源码源（$REPO_URL）拉取失败，正在自动切换备用源（$FALLBACK_REPO_URL）重试..."
        if ! clone_pies_repo "$FALLBACK_REPO_URL" "$REF" "$INSTALL_DIR"; then
          rm -rf "$INSTALL_DIR"
          fail "主源码源（$REPO_URL）与备用源（$FALLBACK_REPO_URL）均克隆失败，请检查网络连接或手动指定 --repo 后重试。"
        fi
        ok "已通过备用源码源完成下载：$FALLBACK_REPO_URL"
      else
        rm -rf "$INSTALL_DIR"
        fail "源码克隆失败（$REPO_URL），请检查网络连接或仓库地址后重试。"
      fi
    fi
  else
    warn "未检测到 git，将直接下载压缩包..."
    if ! download_and_extract_archive "$ARCHIVE_BASE" "$REF" "$INSTALL_DIR"; then
      if [[ "$USER_SET_ARCHIVE" -eq 0 && -n "$FALLBACK_ARCHIVE_BASE" && "$FALLBACK_ARCHIVE_BASE" != "$ARCHIVE_BASE" ]]; then
        warn "主压缩包源下载失败，正在自动切换备用源重试..."
        if ! download_and_extract_archive "$FALLBACK_ARCHIVE_BASE" "$REF" "$INSTALL_DIR"; then
          rm -rf "$INSTALL_DIR"
          fail "主压缩包源与备用源均下载失败，请检查网络连接后重试。"
        fi
        ok "已通过备用源码压缩包完成下载。"
      else
        rm -rf "$INSTALL_DIR"
        fail "下载或解压 pIES 安装包失败，请检查网络连接后重试。"
      fi
    fi
  fi
  ok "项目文件已准备就绪：$INSTALL_DIR"
fi

cd "$INSTALL_DIR"
ABS_INSTALL_DIR="$(pwd)"
mkdir -p "$ABS_INSTALL_DIR/data/stages"

ENV_FILE="$ABS_INSTALL_DIR/.env"
EXISTING_DOCKER_REGISTRY="$(get_env_value "$ENV_FILE" "PIES_DOCKER_REGISTRY")"
EXISTING_PIP_INDEX_URL="$(get_env_value "$ENV_FILE" "PIES_PIP_INDEX_URL")"
EXISTING_NPM_REGISTRY="$(get_env_value "$ENV_FILE" "PIES_NPM_REGISTRY")"
EXISTING_DEBIAN_MIRROR="$(get_env_value "$ENV_FILE" "PIES_DEBIAN_MIRROR")"

if [[ -n "${PIES_DOCKER_REGISTRY+x}" ]]; then
  DOCKER_REGISTRY="$PIES_DOCKER_REGISTRY"
elif [[ "$MIRROR_EXPLICIT" -eq 1 ]]; then
  DOCKER_REGISTRY="$PROFILE_DOCKER_REGISTRY"
else
  DOCKER_REGISTRY="$EXISTING_DOCKER_REGISTRY"
fi
DOCKER_REGISTRY="$(normalize_registry_prefix "$DOCKER_REGISTRY")"

if [[ -n "${PIES_PIP_INDEX_URL+x}" ]]; then
  PIP_INDEX_URL="$PIES_PIP_INDEX_URL"
elif [[ "$MIRROR_EXPLICIT" -eq 1 ]]; then
  PIP_INDEX_URL="$PROFILE_PIP_INDEX_URL"
else
  PIP_INDEX_URL="$EXISTING_PIP_INDEX_URL"
fi

if [[ -n "${PIES_NPM_REGISTRY+x}" ]]; then
  NPM_REGISTRY="$PIES_NPM_REGISTRY"
elif [[ "$MIRROR_EXPLICIT" -eq 1 ]]; then
  NPM_REGISTRY="$PROFILE_NPM_REGISTRY"
else
  NPM_REGISTRY="$EXISTING_NPM_REGISTRY"
fi

if [[ -n "${PIES_DEBIAN_MIRROR+x}" ]]; then
  DEBIAN_MIRROR="$PIES_DEBIAN_MIRROR"
elif [[ "$MIRROR_EXPLICIT" -eq 1 ]]; then
  DEBIAN_MIRROR="$PROFILE_DEBIAN_MIRROR"
else
  DEBIAN_MIRROR="$EXISTING_DEBIAN_MIRROR"
fi

DOCKER_REGISTRY_FALLBACK=0
MIRROR_FALLBACK_APPLIED=0
if [[ "$USER_SET_DOCKER_REGISTRY" -eq 0 ]]; then
  RESOLVED_DOCKER_REGISTRY="$DOCKER_REGISTRY"
  if ! resolve_working_docker_registry "$DOCKER_REGISTRY"; then
    fail "所有内置 Docker 镜像源（官方源与国内镜像）均拉取失败。请检查网络或代理设置，也可通过环境变量 PIES_DOCKER_REGISTRY=\"你的镜像源/\" 指定可用镜像站后重试。"
  fi
  DOCKER_REGISTRY="$RESOLVED_DOCKER_REGISTRY"
  if [[ "$DOCKER_REGISTRY_FALLBACK" -eq 1 ]]; then
    MIRROR_FALLBACK_APPLIED=1
    if [[ -n "$DOCKER_REGISTRY" && "$MIRROR" != "cn" ]]; then
      warn "直连 Docker Hub 失败，已自动切换国内加速源（如仍需强制国际源，请检查代理或显式设置 PIES_DOCKER_REGISTRY=\"\"）。"
      if [[ -z "${PIES_PIP_INDEX_URL+x}" && -z "$PIP_INDEX_URL" ]]; then
        PIP_INDEX_URL="$CN_PIP_INDEX_URL"
      fi
      if [[ -z "${PIES_NPM_REGISTRY+x}" && -z "$NPM_REGISTRY" ]]; then
        NPM_REGISTRY="$CN_NPM_REGISTRY"
      fi
      if [[ -z "${PIES_DEBIAN_MIRROR+x}" && -z "$DEBIAN_MIRROR" ]]; then
        DEBIAN_MIRROR="$CN_DEBIAN_MIRROR"
      fi
    fi
  fi
fi

POSTGRES_IMAGE="${DOCKER_REGISTRY}postgres:16-alpine"

detect_existing_pg_db() {
  local pg_dir="$1"
  [[ -d "$pg_dir" ]] || return 1
  if [[ -f "$pg_dir/PG_VERSION" ]]; then
    return 0
  fi
  if [[ ! -r "$pg_dir" || ! -x "$pg_dir" ]]; then
    if docker image inspect "$POSTGRES_IMAGE" >/dev/null 2>&1; then
      docker run --rm --network none -v "${pg_dir}:/pgdata:ro" "$POSTGRES_IMAGE" test -f /pgdata/PG_VERSION >/dev/null 2>&1
      return $?
    fi
    return 0
  fi
  return 1
}

is_default_local_app_url() {
  local u="$1"
  [[ -z "$u" || "$u" =~ ^http://(localhost|127\.0\.0\.1)(:[0-9]+)?$ ]]
}

# 3. 解析端口与生成/补全 .env 本地部署配置
info "3/5 检查并生成本地配置文件 (.env)..."
HAS_EXISTING_DB=0
if detect_existing_pg_db "$ABS_INSTALL_DIR/data/postgres"; then
  HAS_EXISTING_DB=1
fi

EXISTING_PORT="$(get_env_value "$ENV_FILE" "PIES_PORT")"
if [[ -n "$CLI_PORT" ]]; then
  PORT="$CLI_PORT"
elif [[ -n "$ENV_PORT_RAW" ]]; then
  PORT="$ENV_PORT_RAW"
elif [[ -n "$EXISTING_PORT" ]]; then
  validate_port "$EXISTING_PORT"
  PORT="$EXISTING_PORT"
else
  PORT="8080"
fi

HOST_STAGE_ROOT="${ABS_INSTALL_DIR}/data/stages"
EXISTING_APP_URL="$(get_env_value "$ENV_FILE" "PIES_APP_URL")"
if [[ -n "${PIES_APP_URL:-}" ]]; then
  APP_URL="$PIES_APP_URL"
elif is_default_local_app_url "$EXISTING_APP_URL"; then
  APP_URL="http://localhost:${PORT}"
else
  APP_URL="$EXISTING_APP_URL"
fi

if [[ ! -f "$ENV_FILE" ]]; then
  SECRET_KEY="${PIES_SECRET_KEY:-$(random_hex 32)}"
  if [[ "$HAS_EXISTING_DB" -eq 1 ]]; then
    if [[ -n "${PIES_DB_PASSWORD:-}" ]]; then
      DB_PASSWORD="$PIES_DB_PASSWORD"
    else
      DB_PASSWORD="pies_dev_password"
      warn "检测到已有 PostgreSQL 数据目录但缺少 .env，已保留原默认数据库密码以避免认证失败；若此前自定义过数据库密码，请先在 .env 中设置 PIES_DB_PASSWORD。"
    fi
  else
    DB_PASSWORD="${PIES_DB_PASSWORD:-$(random_hex 16)}"
  fi
  (
    umask 077
    cat > "$ENV_FILE" <<EOF
# 由 pIES 一键安装脚本自动生成（请妥善保管，勿公开提交）
PIES_PORT=${PORT}
PIES_APP_URL=${APP_URL}
PIES_DB_NAME=${PIES_DB_NAME:-pies}
PIES_DB_USER=${PIES_DB_USER:-pies}
PIES_DB_PASSWORD=${DB_PASSWORD}
PIES_SECRET_KEY=${SECRET_KEY}
PIES_DEFAULT_ADMIN_PASSWORD=${PIES_DEFAULT_ADMIN_PASSWORD:-pies-admin-initial}
PIES_JOB_RUNNER_HOST_STAGE_ROOT=${HOST_STAGE_ROOT}
PIES_DOCKER_REGISTRY=${DOCKER_REGISTRY}
PIES_PIP_INDEX_URL=${PIP_INDEX_URL}
PIES_NPM_REGISTRY=${NPM_REGISTRY}
PIES_DEBIAN_MIRROR=${DEBIAN_MIRROR}
EOF
    chmod 600 "$ENV_FILE" 2>/dev/null || true
  )
  ok "已写入本地配置文件 .env（权限 0600，访问端口：${PORT}）。"
else
  upsert_env_value "$ENV_FILE" "PIES_PORT" "$PORT"
  if is_default_local_app_url "$EXISTING_APP_URL" || [[ -n "${PIES_APP_URL:-}" ]]; then
    upsert_env_value "$ENV_FILE" "PIES_APP_URL" "$APP_URL"
  fi
  # 每次运行都同步当前安装目录对应的阶段路径，保证迁移目录后重跑仍生效
  upsert_env_value "$ENV_FILE" "PIES_JOB_RUNNER_HOST_STAGE_ROOT" "$HOST_STAGE_ROOT"

  if [[ -z "$(get_env_value "$ENV_FILE" "PIES_SECRET_KEY")" ]]; then
    upsert_env_value "$ENV_FILE" "PIES_SECRET_KEY" "${PIES_SECRET_KEY:-$(random_hex 32)}"
  fi
  if [[ -z "$(get_env_value "$ENV_FILE" "PIES_DB_PASSWORD")" ]]; then
    if [[ "$HAS_EXISTING_DB" -eq 1 ]]; then
      if [[ -n "${PIES_DB_PASSWORD:-}" ]]; then
        upsert_env_value "$ENV_FILE" "PIES_DB_PASSWORD" "$PIES_DB_PASSWORD"
      else
        upsert_env_value "$ENV_FILE" "PIES_DB_PASSWORD" "pies_dev_password"
        warn "检测到已有数据库目录且 .env 缺少 PIES_DB_PASSWORD，已补全为原默认密码；若此前自定义过数据库密码，请手动核对 .env。"
      fi
    else
      upsert_env_value "$ENV_FILE" "PIES_DB_PASSWORD" "${PIES_DB_PASSWORD:-$(random_hex 16)}"
    fi
  fi
  if [[ -z "$(get_env_value "$ENV_FILE" "PIES_DB_NAME")" ]]; then
    upsert_env_value "$ENV_FILE" "PIES_DB_NAME" "${PIES_DB_NAME:-pies}"
  fi
  if [[ -z "$(get_env_value "$ENV_FILE" "PIES_DB_USER")" ]]; then
    upsert_env_value "$ENV_FILE" "PIES_DB_USER" "${PIES_DB_USER:-pies}"
  fi
  if [[ "$MIRROR_EXPLICIT" -eq 1 || "$MIRROR_FALLBACK_APPLIED" -eq 1 || -n "${PIES_DOCKER_REGISTRY+x}" ]]; then
    upsert_env_value "$ENV_FILE" "PIES_DOCKER_REGISTRY" "$DOCKER_REGISTRY"
  fi
  if [[ "$MIRROR_EXPLICIT" -eq 1 || "$MIRROR_FALLBACK_APPLIED" -eq 1 || -n "${PIES_PIP_INDEX_URL+x}" ]]; then
    upsert_env_value "$ENV_FILE" "PIES_PIP_INDEX_URL" "$PIP_INDEX_URL"
  fi
  if [[ "$MIRROR_EXPLICIT" -eq 1 || "$MIRROR_FALLBACK_APPLIED" -eq 1 || -n "${PIES_NPM_REGISTRY+x}" ]]; then
    upsert_env_value "$ENV_FILE" "PIES_NPM_REGISTRY" "$NPM_REGISTRY"
  fi
  if [[ "$MIRROR_EXPLICIT" -eq 1 || "$MIRROR_FALLBACK_APPLIED" -eq 1 || -n "${PIES_DEBIAN_MIRROR+x}" ]]; then
    upsert_env_value "$ENV_FILE" "PIES_DEBIAN_MIRROR" "$DEBIAN_MIRROR"
  fi
  ok "已同步现有 .env 配置与当前路径（权限 0600，访问端口：${PORT}）。"
fi

# 统一导出最终生效的端口、路径与构建镜像源，避免外部残留环境变量覆盖 .env
export PIES_PORT="$PORT"
export PIES_APP_URL="$APP_URL"
export PIES_JOB_RUNNER_HOST_STAGE_ROOT="$HOST_STAGE_ROOT"
export PIES_DOCKER_REGISTRY="$DOCKER_REGISTRY"
export PIES_PIP_INDEX_URL="$PIP_INDEX_URL"
export PIES_NPM_REGISTRY="$NPM_REGISTRY"
export PIES_DEBIAN_MIRROR="$DEBIAN_MIRROR"

if [[ -n "$DOCKER_REGISTRY" || -n "$PIP_INDEX_URL" || -n "$NPM_REGISTRY" || -n "$DEBIAN_MIRROR" ]]; then
  info "已启用构建镜像加速（Docker: ${DOCKER_REGISTRY:-默认} | PyPI: ${PIP_INDEX_URL:-默认} | npm: ${NPM_REGISTRY:-默认} | Debian: ${DEBIAN_MIRROR:-默认}）"
fi

ENV_ADMIN_PW="$(get_env_value "$ENV_FILE" "PIES_DEFAULT_ADMIN_PASSWORD")"
INIT_ADMIN_PW="${PIES_DEFAULT_ADMIN_PASSWORD:-${ENV_ADMIN_PW:-pies-admin-initial}}"

# 4. 构建并启动 Docker 容器栈
info "4/5 正在构建并启动 pIES 服务（首次启动需要联网构建基础环境与官方计算插件，约 2~5 分钟）..."
docker compose up -d --build --remove-orphans

# 5. 等待服务就绪
if [[ "$WAIT_READY" -eq 1 ]]; then
  info "5/5 等待数据库初始化与官方计算插件就绪..."
  DEADLINE=$(( $(date +%s) + 360 ))
  ELAPSED=0
  READY=0
  while (( $(date +%s) < DEADLINE )); do
    if http_readyz; then
      READY=1
      break
    fi
    sleep 3
    ELAPSED=$(( ELAPSED + 3 ))
    if (( ELAPSED % 15 == 0 )); then
      info "仍在初始化中（已等待 ${ELAPSED}s，首次冷启动会自动构建官方求解与评价插件）..."
    fi
  done

  if [[ "$READY" -ne 1 ]]; then
    warn "等待 6 分钟后尚未检测到 /api/readyz 就绪，容器可能仍在冷启动或遇到网络问题。"
    warn "请执行查看日志：cd \"$ABS_INSTALL_DIR\" && docker compose logs --tail=80 backend job_runner"
    exit 1
  fi
  ok "所有核心服务与官方计算套件均已就绪！"
else
  ok "容器已提交启动（已跳过就绪等待）。"
fi

echo ""
echo "=========================================="
echo "  pIES 安装并启动成功！"
echo "=========================================="
echo "  Web 控制台：   http://localhost:${PORT}"
echo "  内置帮助中心： http://localhost:${PORT}/help/"
if [[ "$HAS_EXISTING_DB" -eq 0 ]]; then
  echo "  管理员账号：   admin"
  echo "  初始密码：     ${INIT_ADMIN_PW}（首次登录会要求设置新密码）"
else
  echo "  账号登录：     沿用已有账号与密码"
fi
echo "  安装目录：     ${ABS_INSTALL_DIR}"
echo ""
echo "  常用命令（在安装目录下执行）："
echo "    停止服务：   docker compose down"
echo "    再次启动：   docker compose up -d"
echo "    查看状态：   docker compose ps"
echo "    查看日志：   docker compose logs -f backend"
echo "    备份/回滚：  bash scripts/pies-ops.sh --help"
echo "=========================================="
echo ""
