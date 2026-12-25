#!/usr/bin/env bash
# pIES 一键安装与启动脚本（Linux / macOS，前提：已安装并启动 Docker 与 Docker Compose v2）
#
# 远程一键安装（中国大陆，推荐，预构建镜像免编译 + 腾讯云 TCR 主 / 阿里云 ACR 备）：
#   curl -fsSL https://pies.maopao.fun/scripts/install.sh | PIES_MIRROR=cn bash
#
# 远程一键安装（国际，GHCR 主 / Docker Hub 备）：
#   curl -fsSL https://pies.maopao.fun/scripts/install.sh | bash
#
# 指定版本标签或自定义端口：
#   curl -fsSL https://pies.maopao.fun/scripts/install.sh | PIES_MIRROR=cn PIES_TAG=v2.0.0 PIES_PORT=8081 bash
#
# 开发者源码构建模式（克隆源码本地构建）：
#   bash scripts/install.sh --source [--mirror cn|global] [--channel stable|latest] [--port 8081] [--dir ./pIES]

set -euo pipefail

DEFAULT_STABLE_TAG="v2.0.0"
DEFAULT_LATEST_BRANCH="master"

ENV_MIRROR_RAW="${PIES_MIRROR:-}"
CLI_MIRROR=""
ENV_CHANNEL_RAW="${PIES_CHANNEL:-}"
CLI_CHANNEL=""
ENV_REPO_URL="${PIES_REPO_URL:-}"
CLI_REPO_URL=""
ENV_ARCHIVE_BASE="${PIES_ARCHIVE_BASE:-}"
CLI_ARCHIVE_BASE=""
ENV_BRANCH="${PIES_BRANCH:-}"
CLI_BRANCH=""
ENV_TAG="${PIES_TAG:-${PIES_REF:-}}"
CLI_TAG=""
INSTALL_DIR="${PIES_INSTALL_DIR:-}"
ENV_PORT_RAW="${PIES_PORT:-}"
CLI_PORT=""
WAIT_READY=1
SOURCE_MODE=0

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
  --mirror <cn|global>    指定镜像源模式（cn=中国大陆 TCR主/ACR备；global=国际 GHCR主/DockerHub备，默认 global）
  --dir <路径>            指定安装目录（默认 ./pIES；若已在部署/项目目录内则直接使用当前目录）
  --port <端口>           指定 Web 访问端口（优先级高于环境变量 PIES_PORT 与已有 .env，默认 8080）
  --tag <标签>            显式指定发布版本标签（如 v2.0.0；镜像模式默认拉取 latest 并自动锁定实际版本）
  --source                使用源码克隆+本地构建模式（开发者模式；传入 --branch 时自动启用）
  --channel <stable|latest>
                          源码模式下指定版本通道（stable=最新正式 Release；latest=master 分支源码）
  --branch <分支>         源码模式下显式指定代码分支（自动启用 --source）
  --repo <URL>            源码模式下指定 Git 仓库地址
  --no-wait               拉起容器后立即返回，不等待首次初始化就绪
  -h, --help              显示本帮助
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mirror)    [[ $# -ge 2 ]] || fail "--mirror 需要指定 cn 或 global"; CLI_MIRROR="$2"; shift 2 ;;
    --channel)   [[ $# -ge 2 ]] || fail "--channel 需要指定 stable 或 latest"; CLI_CHANNEL="$2"; SOURCE_MODE=1; shift 2 ;;
    --dir)       [[ $# -ge 2 ]] || fail "--dir 需要指定路径"; INSTALL_DIR="$2"; shift 2 ;;
    --port)      [[ $# -ge 2 ]] || fail "--port 需要指定端口号"; CLI_PORT="$2"; shift 2 ;;
    --branch)    [[ $# -ge 2 ]] || fail "--branch 需要指定分支名"; CLI_BRANCH="$2"; SOURCE_MODE=1; shift 2 ;;
    --tag|--ref) [[ $# -ge 2 ]] || fail "$1 需要指定标签或引用名"; CLI_TAG="$2"; shift 2 ;;
    --repo)         [[ $# -ge 2 ]] || fail "--repo 需要指定仓库地址"; CLI_REPO_URL="$2"; SOURCE_MODE=1; shift 2 ;;
    --archive-base) [[ $# -ge 2 ]] || fail "--archive-base 需要指定压缩包基础地址"; CLI_ARCHIVE_BASE="$2"; SOURCE_MODE=1; shift 2 ;;
    --source)       SOURCE_MODE=1; shift ;;
    --no-wait)   WAIT_READY=0; shift ;;
    -h|--help)   usage; exit 0 ;;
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

normalize_channel() {
  local raw="$1"
  raw="$(printf '%s' "$raw" | tr '[:upper:]' '[:lower:]')"
  case "$raw" in
    "" ) echo "" ;;
    1|stable|release|rel) echo "stable" ;;
    2|latest|master|source|src|dev|head) echo "latest" ;;
    *) fail "不支持的安装版本通道：$1（可选值：stable 或 latest）" ;;
  esac
}

is_safe_git_ref() {
  local ref="$1"
  [[ -n "$ref" && "$ref" != -* && "$ref" =~ ^[A-Za-z0-9._/+~-]+$ ]]
}

is_interactive_tty() {
  [[ "${PIES_NON_INTERACTIVE:-0}" != "1" ]] || return 1
  [[ "${CI:-}" != "1" && "${CI:-}" != "true" ]] || return 1
  [[ -t 1 ]] || return 1
  if [[ -t 0 ]]; then
    return 0
  fi
  { exec 3<>/dev/tty; } 2>/dev/null || return 1
  exec 3<&- 3>&-
  return 0
}

prompt_install_channel() {
  local choice=""
  local normalized=""
  echo ""
  info "请选择要安装的 pIES 源码版本："
  echo "  [1] 稳定版（最新正式 Release，推荐）"
  echo "  [2] 最新版（直接拉取 ${DEFAULT_LATEST_BRANCH} 分支最新源码）"
  while true; do
    printf '请输入选项 [1/2]（直接回车默认 1）：'
    if [[ -t 0 ]]; then
      if ! IFS= read -r choice; then
        echo ""
        SELECTED_CHANNEL="stable"
        return 0
      fi
    else
      if ! IFS= read -r choice </dev/tty; then
        echo ""
        SELECTED_CHANNEL="stable"
        return 0
      fi
    fi
    choice="$(printf '%s' "$choice" | tr -d '\r' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')"
    normalized="$(printf '%s' "$choice" | tr '[:upper:]' '[:lower:]')"
    case "$normalized" in
      ""|1|stable|release|rel)
        SELECTED_CHANNEL="stable"
        return 0
        ;;
      2|latest|master|source|src|dev|head)
        SELECTED_CHANNEL="latest"
        return 0
        ;;
      *)
        warn "无效选项「${choice}」，请输入 1（稳定版）或 2（最新版），或直接回车默认选择稳定版。"
        ;;
    esac
  done
}

fetch_http_text() {
  local url="$1"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --connect-timeout 5 --max-time 15 "$url" 2>/dev/null
  elif command -v wget >/dev/null 2>&1; then
    wget -qO- --timeout=15 --tries=1 "$url" 2>/dev/null
  else
    return 1
  fi
}

download_file() {
  local url="$1" dest="$2"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL --connect-timeout 8 --max-time 30 "$url" -o "$dest" 2>/dev/null
  elif command -v wget >/dev/null 2>&1; then
    wget -q --timeout=30 --tries=2 -O "$dest" "$url" 2>/dev/null
  else
    return 1
  fi
}

download_from_mirrors() {
  local rel_path="$1" dest="$2" ref="${3:-master}"
  local tmp="${dest}.tmp.$$"
  local urls=()
  if [[ "$MIRROR" == "cn" ]]; then
    urls=(
      "https://gitee.com/ThermalEng/pIES/raw/${ref}/${rel_path}"
      "https://pies.maopao.fun/${rel_path}"
      "https://raw.githubusercontent.com/ThermalEng/pIES/${ref}/${rel_path}"
    )
  else
    urls=(
      "https://raw.githubusercontent.com/ThermalEng/pIES/${ref}/${rel_path}"
      "https://pies.maopao.fun/${rel_path}"
      "https://gitee.com/ThermalEng/pIES/raw/${ref}/${rel_path}"
    )
  fi
  local u
  for u in "${urls[@]}"; do
    if download_file "$u" "$tmp" && [[ -s "$tmp" ]]; then
      mv -f "$tmp" "$dest"
      return 0
    fi
    rm -f "$tmp"
  done
  return 1
}

fetch_github_latest_release() {
  local url="https://github.com/ThermalEng/pIES/releases/latest"
  local loc=""
  if command -v curl >/dev/null 2>&1; then
    loc="$(curl -fsSI --connect-timeout 5 --max-time 10 "$url" 2>/dev/null \
      | awk 'tolower($1)=="location:" { sub(/\r$/, "", $2); print $2; exit }')" || true
  elif command -v wget >/dev/null 2>&1; then
    loc="$(wget --max-redirect=0 --spider -S --timeout=10 --tries=1 "$url" 2>&1 \
      | awk 'tolower($1)=="location:" { sub(/\r$/, "", $2); print $2; exit }')" || true
  else
    return 1
  fi
  if [[ "$loc" =~ /releases/tag/([^/?#[:space:]]+) ]]; then
    local tag="${BASH_REMATCH[1]}"
    if is_safe_git_ref "$tag"; then
      printf '%s' "$tag"
      return 0
    fi
  fi
  return 1
}

fetch_gitee_latest_release() {
  local body="" tag=""
  body="$(fetch_http_text "https://gitee.com/api/v5/repos/ThermalEng/pIES/releases/latest" || true)"
  if [[ -n "$body" ]]; then
    tag="$(printf '%s' "$body" | grep -oE '"tag_name"[[:space:]]*:[[:space:]]*"[^"]+"' | head -n 1 | sed -E 's/^"tag_name"[[:space:]]*:[[:space:]]*"([^"]+)"$/\1/')"
    if is_safe_git_ref "$tag"; then
      printf '%s' "$tag"
      return 0
    fi
  fi
  body="$(fetch_http_text "https://gitee.com/api/v5/repos/ThermalEng/pIES/tags?per_page=100" || true)"
  if [[ -n "$body" ]]; then
    tag="$(printf '%s' "$body" \
      | grep -oE '"name"[[:space:]]*:[[:space:]]*"v[0-9]+\.[0-9]+\.[0-9]+"' \
      | sed -E 's/^"name"[[:space:]]*:[[:space:]]*"([^"]+)"$/\1/' \
      | awk -F. '
          /^v[0-9]+\.[0-9]+\.[0-9]+$/ {
            s = substr($0, 2)
            split(s, p, ".")
            printf "%09d.%09d.%09d %s\n", p[1]+0, p[2]+0, p[3]+0, $0
          }
        ' \
      | LC_ALL=C sort \
      | tail -n 1 \
      | awk '{ print $2 }')"
    if is_safe_git_ref "$tag"; then
      printf '%s' "$tag"
      return 0
    fi
  fi
  return 1
}

resolve_latest_release_tag() {
  local tag=""
  if [[ "$MIRROR" == "cn" ]]; then
    tag="$(fetch_gitee_latest_release || true)"
    [[ -n "$tag" ]] || tag="$(fetch_github_latest_release || true)"
  else
    tag="$(fetch_github_latest_release || true)"
    [[ -n "$tag" ]] || tag="$(fetch_gitee_latest_release || true)"
  fi
  if [[ -n "$tag" ]]; then
    printf '%s' "$tag"
    return 0
  fi
  return 1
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

CHANNEL_EXPLICIT=0
CHANNEL=""
if [[ -n "$CLI_CHANNEL" ]]; then
  CHANNEL="$(normalize_channel "$CLI_CHANNEL")"
  CHANNEL_EXPLICIT=1
elif [[ -n "$ENV_CHANNEL_RAW" ]]; then
  CHANNEL="$(normalize_channel "$ENV_CHANNEL_RAW")"
  CHANNEL_EXPLICIT=1
fi

if [[ -n "$ENV_BRANCH" ]]; then
  SOURCE_MODE=1
fi
if [[ "$CHANNEL_EXPLICIT" -eq 1 || -n "${PIES_REPO_URL:-}" || -n "${PIES_ARCHIVE_BASE:-}" || "${PIES_INSTALL_MODE:-}" == "source" ]]; then
  SOURCE_MODE=1
fi

REF_EXPLICIT=0
REF=""
REF_KIND="tag"
if [[ -n "$CLI_TAG" ]]; then
  REF="$CLI_TAG"
  REF_KIND="tag"
  REF_EXPLICIT=1
elif [[ -n "$CLI_BRANCH" ]]; then
  REF="$CLI_BRANCH"
  REF_KIND="branch"
  REF_EXPLICIT=1
elif [[ -n "$ENV_TAG" ]]; then
  REF="$ENV_TAG"
  REF_KIND="tag"
  REF_EXPLICIT=1
elif [[ -n "$ENV_BRANCH" ]]; then
  REF="$ENV_BRANCH"
  REF_KIND="branch"
  REF_EXPLICIT=1
fi

# 四仓镜像定义（切片 1）：TCR 主 / ACR 备（国内），GHCR 主 / Docker Hub 备（国际）
TCR_IMAGE_PREFIX="ccr.ccs.tencentyun.com/pies"
ACR_IMAGE_PREFIX="crpi-ty6fp8mdtqs2ifv2.cn-hangzhou.personal.cr.aliyuncs.com/pies"
GHCR_IMAGE_PREFIX="ghcr.io/thermaleng"
DOCKERHUB_IMAGE_PREFIX="docker.io/wcysylmc666"

CN_DOCKER_REGISTRY_PRIMARY="docker.m.daocloud.io/library/"
CN_DOCKER_REGISTRY_BACKUP="docker.1ms.run/library/"
CN_PIP_INDEX_URL="https://mirrors.aliyun.com/pypi/simple"
CN_NPM_REGISTRY="https://registry.npmmirror.com"
CN_DEBIAN_MIRROR="https://mirrors.aliyun.com"

GITEE_ARCHIVE_BASE="https://gitee.com/ThermalEng/pIES/repository/archive"

if [[ "$MIRROR" == "cn" ]]; then
  DEFAULT_REPO_URL="https://gitee.com/ThermalEng/pIES.git"
  FALLBACK_REPO_URL="https://github.com/ThermalEng/pIES.git"
  PROFILE_DOCKER_REGISTRY="$CN_DOCKER_REGISTRY_PRIMARY"
  PROFILE_PIP_INDEX_URL="$CN_PIP_INDEX_URL"
  PROFILE_NPM_REGISTRY="$CN_NPM_REGISTRY"
  PROFILE_DEBIAN_MIRROR="$CN_DEBIAN_MIRROR"
else
  DEFAULT_REPO_URL="https://github.com/ThermalEng/pIES.git"
  FALLBACK_REPO_URL="https://gitee.com/ThermalEng/pIES.git"
  PROFILE_DOCKER_REGISTRY=""
  PROFILE_PIP_INDEX_URL=""
  PROFILE_NPM_REGISTRY=""
  PROFILE_DEBIAN_MIRROR=""
fi

USER_SET_REPO=0
[[ -n "$CLI_REPO_URL" || -n "$ENV_REPO_URL" ]] && USER_SET_REPO=1
USER_SET_ARCHIVE=0
[[ -n "$CLI_ARCHIVE_BASE" || -n "$ENV_ARCHIVE_BASE" ]] && USER_SET_ARCHIVE=1
USER_SET_DOCKER_REGISTRY=0
[[ -n "${PIES_DOCKER_REGISTRY+x}" ]] && USER_SET_DOCKER_REGISTRY=1

REPO_URL="${CLI_REPO_URL:-${ENV_REPO_URL:-$DEFAULT_REPO_URL}}"

validate_port() {
  local p="$1"
  if ! [[ "$p" =~ ^[0-9]+$ ]] || (( p < 1 || p > 65535 )); then
    fail "端口号无效：$p（请填写 1~65535 之间的整数）"
  fi
}

[[ -z "$CLI_PORT" ]] || validate_port "$CLI_PORT"
[[ -z "$ENV_PORT_RAW" ]] || validate_port "$ENV_PORT_RAW"

is_pies_source_repo() {
  local d="$1"
  [[ -f "$d/docker-compose.yml" && -f "$d/backend/Dockerfile" && -f "$d/frontend/Dockerfile" ]]
}

is_pies_release_dir() {
  local d="$1"
  [[ -f "$d/docker-compose.yml" && ! -f "$d/backend/Dockerfile" ]] && grep -q 'pies-backend' "$d/docker-compose.yml" 2>/dev/null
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

probe_release_image_prefix() {
  local prefix="$1" tag="$2"
  local probe_img="${prefix}/pies-backend:${tag}"
  if docker image inspect "$probe_img" >/dev/null 2>&1; then
    return 0
  fi
  if run_with_timeout 20 docker manifest inspect "$probe_img" >/dev/null 2>&1; then
    return 0
  fi
  run_with_timeout 45 docker pull "${prefix}/pies-plugin-base:${tag}" >/dev/null 2>&1
}

pull_with_registry_fallback() {
  local tag="$1"
  local candidates=()
  local has_custom_infra=0
  local custom_infra=""
  if [[ -n "${PIES_INFRA_PREFIX:-}" ]]; then
    has_custom_infra=1
    custom_infra="$(normalize_registry_prefix "${PIES_INFRA_PREFIX}")"
  fi
  if [[ -n "${PIES_IMAGE_PREFIX:-}" ]]; then
    candidates=("${PIES_IMAGE_PREFIX%/}")
  elif [[ "$MIRROR" == "cn" ]]; then
    candidates=("$TCR_IMAGE_PREFIX" "$ACR_IMAGE_PREFIX" "$GHCR_IMAGE_PREFIX")
  else
    candidates=("$GHCR_IMAGE_PREFIX" "$DOCKERHUB_IMAGE_PREFIX")
  fi
  local idx=0 cand cand_infra
  for cand in "${candidates[@]}"; do
    if ((has_custom_infra)); then
      cand_infra="$custom_infra"
    elif [[ "$cand" == "$TCR_IMAGE_PREFIX" || "$cand" == "$ACR_IMAGE_PREFIX" ]]; then
      cand_infra="${cand}/"
    else
      cand_infra=""
    fi
    if [[ "$idx" -eq 0 ]]; then
      info "4/5 正在拉取预构建镜像（仓库：${cand}，标签：${tag}）..."
    else
      warn "主镜像仓库拉取失败，自动切换备用源重试（${cand}）..."
    fi
    export PIES_IMAGE_PREFIX="$cand"
    export PIES_INFRA_PREFIX="$cand_infra"
    if docker compose pull; then
      RESOLVED_IMAGE_PREFIX="$cand"
      RESOLVED_INFRA_PREFIX="$cand_infra"
      if [[ "$idx" -gt 0 ]]; then
        ok "已自动切换至可用镜像仓库：${cand}"
      fi
      return 0
    fi
    idx=$((idx + 1))
  done
  return 1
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

  local idx=0 label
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

detect_existing_pg_db() {
  local pg_dir="$1" pg_img="$2"
  [[ -d "$pg_dir" ]] || return 1
  if [[ -f "$pg_dir/PG_VERSION" ]]; then
    return 0
  fi
  if [[ ! -r "$pg_dir" || ! -x "$pg_dir" ]]; then
    if docker image inspect "$pg_img" >/dev/null 2>&1; then
      docker run --rm --network none -v "${pg_dir}:/pgdata:ro" "$pg_img" test -f /pgdata/PG_VERSION >/dev/null 2>&1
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

echo ""
echo "=========================================="
echo "  pIES 综合能源系统规划平台 · 一键安装"
echo "=========================================="
echo ""

# 1. 检查 Docker 与 Docker Compose v2（已装好环境的老用户直接跳过引导）
info "1/5 检查 Docker 环境..."
if ! command -v docker >/dev/null 2>&1; then
  OS_NAME="$(uname -s 2>/dev/null || echo unknown)"
  warn "未检测到 Docker 环境，pIES 需要先安装 Docker 与 Docker Compose v2。"
  echo ""
  if [[ "$OS_NAME" == "Darwin" ]]; then
    echo "  推荐安装方式（macOS）："
    if command -v brew >/dev/null 2>&1; then
      echo "    方式 1（一键命令行）：brew install --cask docker"
      echo "    方式 2（图形安装包）：https://www.docker.com/products/docker-desktop/"
      if is_interactive_tty; then
        echo ""
        if [[ -t 0 ]]; then
          read -r -p "是否现在使用 Homebrew 自动安装 Docker Desktop？[y/N] " _ans || _ans=""
        else
          read -r -p "是否现在使用 Homebrew 自动安装 Docker Desktop？[y/N] " _ans </dev/tty || _ans=""
        fi
        case "$_ans" in
          y|Y|yes|YES)
            info "正在执行：brew install --cask docker"
            brew install --cask docker || fail "Docker Desktop 自动安装失败，请打开 https://www.docker.com/products/docker-desktop/ 手动下载安装。"
            ok "Docker Desktop 安装完成！请打开 Applications 中的 Docker，等待图标显示 Engine running 后重新运行本安装脚本。"
            exit 0
            ;;
        esac
      fi
    else
      echo "    请前往官网下载 Docker Desktop 安装包（.dmg）：https://www.docker.com/products/docker-desktop/"
    fi
    fail "请先安装并启动 Docker Desktop，等待显示 Engine running 后重新运行本脚本。"
  else
    echo "  推荐的一键安装脚本（自动安装 Docker Engine + Compose v2）："
    echo "    中国大陆（推荐，自动选国内源）：bash <(curl -fsSL https://linuxmirrors.cn/docker.sh)"
    echo "    官方脚本（阿里云镜像）：        curl -fsSL https://get.docker.com | sh -s -- --mirror Aliyun"
    echo "    官方脚本（国际源）：            curl -fsSL https://get.docker.com | sh"
    echo "    官方文档：                      https://docs.docker.com/engine/install/"
    if is_interactive_tty && command -v curl >/dev/null 2>&1; then
      echo ""
      if [[ "$MIRROR" == "cn" ]]; then
        _docker_url="https://linuxmirrors.cn/docker.sh"
        _docker_label="LinuxMirrors 国内一键脚本"
      else
        _docker_url="https://get.docker.com"
        _docker_label="Docker 官方一键脚本"
      fi
      if [[ -t 0 ]]; then
        read -r -p "是否现在运行 ${_docker_label} 安装 Docker？[y/N] " _ans || _ans=""
      else
        read -r -p "是否现在运行 ${_docker_label} 安装 Docker？[y/N] " _ans </dev/tty || _ans=""
      fi
      case "$_ans" in
        y|Y|yes|YES)
          _tmp_docker_script="$(mktemp)"
          info "正在下载并执行：${_docker_url}"
          if ! curl -fsSL "$_docker_url" -o "$_tmp_docker_script"; then
            rm -f "$_tmp_docker_script"
            fail "下载 Docker 安装脚本失败（${_docker_url}），请检查网络或按上方命令手动安装后重试。"
          fi
          if ! bash "$_tmp_docker_script"; then
            rm -f "$_tmp_docker_script"
            fail "Docker 自动安装失败，请按上方命令手动安装后重试。"
          fi
          rm -f "$_tmp_docker_script"
          ok "Docker 安装完成！请确保服务已启动（sudo systemctl start docker），并将当前用户加入 docker 组（sudo usermod -aG docker \$USER 后重新登录），然后重新运行本脚本。"
          exit 0
          ;;
      esac
    fi
    fail "请先安装 Docker 与 Docker Compose v2 后重新运行本脚本。"
  fi
fi
if ! docker info >/dev/null 2>&1; then
  OS_NAME="$(uname -s 2>/dev/null || echo unknown)"
  if [[ "$OS_NAME" == "Darwin" ]]; then
    fail "Docker Desktop 尚未启动或引擎未就绪。
  请打开 Docker Desktop（或运行：open -a Docker），等待状态变为 Engine running 后重新运行本脚本。"
  fi
  fail "Docker 服务未运行，或当前用户无权访问 Docker。
  请尝试：
    1) 启动服务：sudo systemctl start docker
    2) 若提示权限不足：将当前用户加入 docker 组（sudo usermod -aG docker \$USER 后重新登录），或使用 sudo 运行本脚本。"
fi
if ! docker compose version >/dev/null 2>&1; then
  OS_NAME="$(uname -s 2>/dev/null || echo unknown)"
  if [[ "$OS_NAME" == "Darwin" ]]; then
    fail "未检测到 Docker Compose v2 插件（docker compose）。请更新至最新版 Docker Desktop 后重试。"
  fi
  fail "未检测到 Docker Compose v2 插件（docker compose）。
  可重新运行一键脚本补齐：
    中国大陆：bash <(curl -sSL https://linuxmirrors.cn/docker.sh)
    国际源：  curl -fsSL https://get.docker.com | sh"
fi
ok "Docker 与 Docker Compose 环境正常。"

# 判断运行模式：显式 --source 或当前位于源码仓库目录内且未要求仅装部署目录时走源码模式；默认走预构建镜像模式
LOCAL_SOURCE_REPO=""
SCRIPT_SOURCE="${BASH_SOURCE[0]:-}"
if [[ -n "$SCRIPT_SOURCE" && -f "$SCRIPT_SOURCE" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_SOURCE")" && pwd)"
  REPO_CANDIDATE="$(cd "$SCRIPT_DIR/.." && pwd)"
  if is_pies_source_repo "$REPO_CANDIDATE"; then
    LOCAL_SOURCE_REPO="$REPO_CANDIDATE"
  fi
fi

if [[ -z "$INSTALL_DIR" ]]; then
  if [[ "$SOURCE_MODE" -eq 1 && -n "$LOCAL_SOURCE_REPO" ]]; then
    INSTALL_DIR="$LOCAL_SOURCE_REPO"
  elif is_pies_release_dir "$(pwd)"; then
    INSTALL_DIR="$(pwd)"
  elif [[ "$SOURCE_MODE" -eq 0 && -n "$LOCAL_SOURCE_REPO" && -z "${PIES_INSTALL_DIR:-}" && "${PIES_INSTALL_MODE:-}" != "image" ]]; then
    # 在源码仓库本地直接运行 scripts/install.sh 时自动保持源码模式
    SOURCE_MODE=1
    INSTALL_DIR="$LOCAL_SOURCE_REPO"
  elif [[ "${PIES_INSTALL_MODE:-}" != "image" ]] && is_pies_source_repo "$(pwd)"; then
    SOURCE_MODE=1
    INSTALL_DIR="$(pwd)"
  else
    INSTALL_DIR="$(pwd)/pIES"
  fi
elif is_pies_source_repo "$INSTALL_DIR"; then
  SOURCE_MODE=1
fi

if [[ "$SOURCE_MODE" -eq 0 ]]; then
  # ==================== 预构建 Docker 镜像模式（默认推荐，零源码/零编译） ====================
  info "2/5 准备 pIES 部署目录与编排文件（预构建镜像模式）..."
  if [[ -e "$INSTALL_DIR" ]] && ! is_pies_release_dir "$INSTALL_DIR" && [[ -n "$(ls -A "$INSTALL_DIR" 2>/dev/null || true)" ]]; then
    fail "目标目录 $INSTALL_DIR 已存在且非空，且不是 pIES 部署目录。请通过 --dir 指定其他目录。"
  fi
  mkdir -p "$INSTALL_DIR/scripts" "$INSTALL_DIR/backups" "$INSTALL_DIR/data/stages"
  cd "$INSTALL_DIR"
  ABS_INSTALL_DIR="$(pwd)"

  ENV_FILE="$ABS_INSTALL_DIR/.env"
  PULL_TAG="${REF:-latest}"
  if [[ "$REF_EXPLICIT" -eq 0 ]]; then
    EXISTING_VERSION="$(get_env_value "$ENV_FILE" "PIES_VERSION")"
    if [[ -n "$EXISTING_VERSION" ]]; then
      PULL_TAG="$EXISTING_VERSION"
    fi
  fi
  RAW_REF="master"
  if [[ "$REF_EXPLICIT" -eq 1 && "$REF_KIND" == "tag" ]]; then
    RAW_REF="$REF"
  fi

  if [[ -n "$LOCAL_SOURCE_REPO" && -f "$LOCAL_SOURCE_REPO/deploy/docker-compose.release.yml" ]]; then
    cp "$LOCAL_SOURCE_REPO/deploy/docker-compose.release.yml" "$ABS_INSTALL_DIR/docker-compose.yml"
    cp "$LOCAL_SOURCE_REPO/scripts/pies-ops.sh" "$ABS_INSTALL_DIR/scripts/pies-ops.sh"
  else
    download_from_mirrors "deploy/docker-compose.release.yml" "$ABS_INSTALL_DIR/docker-compose.yml" "$RAW_REF" \
      || download_from_mirrors "deploy/docker-compose.release.yml" "$ABS_INSTALL_DIR/docker-compose.yml" "master" \
      || fail "下载 docker-compose.release.yml 失败，请检查网络连接。"
    download_from_mirrors "scripts/pies-ops.sh" "$ABS_INSTALL_DIR/scripts/pies-ops.sh" "$RAW_REF" \
      || download_from_mirrors "scripts/pies-ops.sh" "$ABS_INSTALL_DIR/scripts/pies-ops.sh" "master" \
      || fail "下载 scripts/pies-ops.sh 失败，请检查网络连接。"
  fi
  chmod +x "$ABS_INSTALL_DIR/scripts/pies-ops.sh"
  ok "部署编排与运维脚本已就绪：$ABS_INSTALL_DIR"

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

  RESOLVED_IMAGE_PREFIX="${PIES_IMAGE_PREFIX:-$GHCR_IMAGE_PREFIX}"
  RESOLVED_IMAGE_PREFIX="${RESOLVED_IMAGE_PREFIX%/}"
  if [[ -n "${PIES_INFRA_PREFIX:-}" ]]; then
    RESOLVED_INFRA_PREFIX="$(normalize_registry_prefix "${PIES_INFRA_PREFIX}")"
  elif [[ "$MIRROR" == "cn" && -z "${PIES_IMAGE_PREFIX:-}" ]]; then
    RESOLVED_IMAGE_PREFIX="$TCR_IMAGE_PREFIX"
    RESOLVED_INFRA_PREFIX="${TCR_IMAGE_PREFIX}/"
  else
    RESOLVED_INFRA_PREFIX=""
  fi

  PIP_INDEX_URL="${PIES_PIP_INDEX_URL:-$(get_env_value "$ENV_FILE" "PIES_PIP_INDEX_URL")}"
  if [[ -z "$PIP_INDEX_URL" && "$MIRROR" == "cn" ]]; then
    PIP_INDEX_URL="$CN_PIP_INDEX_URL"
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

  info "3/5 检查并生成本地配置文件 (.env)..."
  if [[ ! -f "$ENV_FILE" ]]; then
    SECRET_KEY="${PIES_SECRET_KEY:-$(random_hex 32)}"
    DB_PASSWORD="${PIES_DB_PASSWORD:-$(random_hex 16)}"
    (
      umask 077
      cat > "$ENV_FILE" <<EOF
# 由 pIES 一键安装脚本自动生成（预构建镜像模式，请妥善保管，勿公开提交）
PIES_PORT=${PORT}
PIES_APP_URL=${APP_URL}
PIES_DB_NAME=${PIES_DB_NAME:-pies}
PIES_DB_USER=${PIES_DB_USER:-pies}
PIES_DB_PASSWORD=${DB_PASSWORD}
PIES_SECRET_KEY=${SECRET_KEY}
PIES_DEFAULT_ADMIN_PASSWORD=${PIES_DEFAULT_ADMIN_PASSWORD:-pies-admin-initial}
PIES_MIRROR=${MIRROR}
PIES_IMAGE_PREFIX=${RESOLVED_IMAGE_PREFIX}
PIES_INFRA_PREFIX=${RESOLVED_INFRA_PREFIX}
PIES_VERSION=${PULL_TAG}
PIES_HOST_DEPLOY_DIR=${ABS_INSTALL_DIR}
PIES_JOB_RUNNER_HOST_STAGE_ROOT=${HOST_STAGE_ROOT}
PIES_AUTO_UPGRADE_ENABLED=${PIES_AUTO_UPGRADE_ENABLED:-true}
PIES_PIP_INDEX_URL=${PIP_INDEX_URL}
EOF
      chmod 600 "$ENV_FILE" 2>/dev/null || true
    )
    ok "已写入本地配置文件 .env（权限 0600，访问端口：${PORT}）。"
  else
    upsert_env_value "$ENV_FILE" "PIES_PORT" "$PORT"
    if is_default_local_app_url "$EXISTING_APP_URL" || [[ -n "${PIES_APP_URL:-}" ]]; then
      upsert_env_value "$ENV_FILE" "PIES_APP_URL" "$APP_URL"
    fi
    upsert_env_value "$ENV_FILE" "PIES_HOST_DEPLOY_DIR" "$ABS_INSTALL_DIR"
    upsert_env_value "$ENV_FILE" "PIES_JOB_RUNNER_HOST_STAGE_ROOT" "$HOST_STAGE_ROOT"
    upsert_env_value "$ENV_FILE" "PIES_MIRROR" "$MIRROR"
    upsert_env_value "$ENV_FILE" "PIES_IMAGE_PREFIX" "$RESOLVED_IMAGE_PREFIX"
    upsert_env_value "$ENV_FILE" "PIES_INFRA_PREFIX" "$RESOLVED_INFRA_PREFIX"
    upsert_env_value "$ENV_FILE" "PIES_VERSION" "$PULL_TAG"
    [[ -n "$PIP_INDEX_URL" ]] && upsert_env_value "$ENV_FILE" "PIES_PIP_INDEX_URL" "$PIP_INDEX_URL"
    if [[ -z "$(get_env_value "$ENV_FILE" "PIES_SECRET_KEY")" ]]; then
      upsert_env_value "$ENV_FILE" "PIES_SECRET_KEY" "${PIES_SECRET_KEY:-$(random_hex 32)}"
    fi
    if [[ -z "$(get_env_value "$ENV_FILE" "PIES_DB_PASSWORD")" ]]; then
      upsert_env_value "$ENV_FILE" "PIES_DB_PASSWORD" "${PIES_DB_PASSWORD:-$(random_hex 16)}"
    fi
    if [[ -z "$(get_env_value "$ENV_FILE" "PIES_DEFAULT_ADMIN_PASSWORD")" ]]; then
      upsert_env_value "$ENV_FILE" "PIES_DEFAULT_ADMIN_PASSWORD" "${PIES_DEFAULT_ADMIN_PASSWORD:-pies-admin-initial}"
    fi
    ok "已同步现有 .env 配置与当前路径（权限 0600，访问端口：${PORT}）。"
  fi

  export PIES_PORT="$PORT"
  export PIES_APP_URL="$APP_URL"
  export PIES_MIRROR="$MIRROR"
  export PIES_VERSION="$PULL_TAG"
  export PIES_HOST_DEPLOY_DIR="$ABS_INSTALL_DIR"
  export PIES_JOB_RUNNER_HOST_STAGE_ROOT="$HOST_STAGE_ROOT"
  export PIES_PIP_INDEX_URL="$PIP_INDEX_URL"

  pull_with_registry_fallback "$PULL_TAG" \
    || fail "所有内置 Docker 镜像仓库均拉取失败，请检查网络或通过 PIES_IMAGE_PREFIX 指定镜像前缀后重试。"
  upsert_env_value "$ENV_FILE" "PIES_IMAGE_PREFIX" "$RESOLVED_IMAGE_PREFIX"
  upsert_env_value "$ENV_FILE" "PIES_INFRA_PREFIX" "$RESOLVED_INFRA_PREFIX"
  export PIES_IMAGE_PREFIX="$RESOLVED_IMAGE_PREFIX"
  export PIES_INFRA_PREFIX="$RESOLVED_INFRA_PREFIX"

  PG_IMG="${RESOLVED_INFRA_PREFIX}postgres:16-alpine"
  HAS_EXISTING_DB=0
  if detect_existing_pg_db "$ABS_INSTALL_DIR/data/postgres" "$PG_IMG"; then
    HAS_EXISTING_DB=1
  fi

  # 若拉取的是 latest，则按后端镜像内嵌的 fun.maopao.pies.release-tag 自动锁定具体版本号（零额外下载）
  INSTALLED_VERSION_LABEL="$PULL_TAG"
  if [[ "$PULL_TAG" == "latest" ]]; then
    PINNED_TAG="$(docker inspect "${RESOLVED_IMAGE_PREFIX}/pies-backend:latest" \
      --format '{{index .Config.Labels "fun.maopao.pies.release-tag"}}' 2>/dev/null | tr -d '[:space:]' || true)"
    if [[ "$PINNED_TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.-]+)?$ ]]; then
      for svc_img in pies-backend pies-web pies-job-runner pies-plugin-base; do
        docker tag "${RESOLVED_IMAGE_PREFIX}/${svc_img}:latest" "${RESOLVED_IMAGE_PREFIX}/${svc_img}:${PINNED_TAG}" 2>/dev/null || true
      done
      upsert_env_value "$ENV_FILE" "PIES_VERSION" "$PINNED_TAG"
      export PIES_VERSION="$PINNED_TAG"
      INSTALLED_VERSION_LABEL="${PINNED_TAG}（预构建镜像，已自动锁定）"
      ok "已按镜像元数据自动锁定版本：${PINNED_TAG}"
    fi
  else
    INSTALLED_VERSION_LABEL="${PULL_TAG}（预构建镜像）"
  fi

  info "正在启动 pIES 容器栈..."
  docker compose up -d --remove-orphans

  ENV_ADMIN_PW="$(get_env_value "$ENV_FILE" "PIES_DEFAULT_ADMIN_PASSWORD")"
  INIT_ADMIN_PW="${PIES_DEFAULT_ADMIN_PASSWORD:-${ENV_ADMIN_PW:-pies-admin-initial}}"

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
        info "仍在初始化中（已等待 ${ELAPSED}s）..."
      fi
    done
    if [[ "$READY" -ne 1 ]]; then
      warn "等待 6 分钟后尚未检测到 /api/readyz 就绪，请查看日志：cd \"$ABS_INSTALL_DIR\" && docker compose logs --tail=80 backend job_runner"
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
  echo "  安装版本：     ${INSTALLED_VERSION_LABEL}"
  echo "  镜像源：       ${RESOLVED_IMAGE_PREFIX}"
  echo "  安装目录：     ${ABS_INSTALL_DIR}"
  echo ""
  echo "  常用命令（在安装目录下执行）："
  echo "    停止服务：   docker compose down"
  echo "    再次启动：   docker compose up -d"
  echo "    查看状态：   docker compose ps"
  echo "    查看日志：   docker compose logs -f backend"
  echo "    升级/备份：  bash scripts/pies-ops.sh --help"
  echo "=========================================="
  echo ""
  exit 0
fi

# ==================== 开发者源码构建模式 ====================
info "2/5 准备 pIES 源码目录..."
INSTALLED_VERSION_LABEL="本地已有目录"
if is_pies_source_repo "$INSTALL_DIR"; then
  ok "已定位本地 pIES 源码目录：$INSTALL_DIR"
else
  if [[ -e "$INSTALL_DIR" ]] && [[ -n "$(ls -A "$INSTALL_DIR" 2>/dev/null || true)" ]]; then
    fail "目标目录 $INSTALL_DIR 已存在且非空，且不是 pIES 项目目录。请通过 --dir 指定其他目录。"
  fi

  if [[ "$REF_EXPLICIT" -eq 1 ]]; then
    if [[ "$REF_KIND" == "tag" ]]; then
      INSTALLED_VERSION_LABEL="${REF}（指定标签）"
    else
      INSTALLED_VERSION_LABEL="${REF}（指定分支源码）"
    fi
  else
    SELECTED_CHANNEL="$CHANNEL"
    if [[ "$CHANNEL_EXPLICIT" -eq 0 ]]; then
      if is_interactive_tty; then
        prompt_install_channel
      else
        SELECTED_CHANNEL="stable"
      fi
    fi

    if [[ "$SELECTED_CHANNEL" == "latest" ]]; then
      REF="$DEFAULT_LATEST_BRANCH"
      REF_KIND="branch"
      INSTALLED_VERSION_LABEL="${REF}（最新版源码）"
      info "已选择最新版：将直接拉取 ${REF} 分支最新源码。"
    else
      info "正在查询最新正式 Release 版本..."
      RESOLVED_TAG="$(resolve_latest_release_tag || true)"
      if [[ -n "$RESOLVED_TAG" ]]; then
        REF="$RESOLVED_TAG"
        INSTALLED_VERSION_LABEL="${REF}（稳定版 Release）"
        ok "已选择稳定版：最新正式 Release ${REF}"
      else
        REF="$DEFAULT_STABLE_TAG"
        INSTALLED_VERSION_LABEL="${REF}（稳定版默认 Release）"
        warn "未能在线获取最新 Release 标签，已回退使用默认稳定版本：${REF}"
      fi
      REF_KIND="tag"
    fi
  fi

  if [[ "$REF_KIND" == "tag" ]]; then
    GITHUB_ARCHIVE_BASE="https://github.com/ThermalEng/pIES/archive/refs/tags"
  else
    GITHUB_ARCHIVE_BASE="https://github.com/ThermalEng/pIES/archive/refs/heads"
  fi
  if [[ "$MIRROR" == "cn" ]]; then
    DEFAULT_ARCHIVE_BASE="$GITEE_ARCHIVE_BASE"
    FALLBACK_ARCHIVE_BASE="$GITHUB_ARCHIVE_BASE"
  else
    DEFAULT_ARCHIVE_BASE="$GITHUB_ARCHIVE_BASE"
    FALLBACK_ARCHIVE_BASE="$GITEE_ARCHIVE_BASE"
  fi
  ARCHIVE_BASE="${CLI_ARCHIVE_BASE:-${ENV_ARCHIVE_BASE:-$DEFAULT_ARCHIVE_BASE}}"

  mkdir -p "$(dirname "$INSTALL_DIR")"
  if command -v git >/dev/null 2>&1; then
    info "正在下载 pIES 源码（引用：$REF，源：$REPO_URL）到 $INSTALL_DIR ..."
    if ! clone_pies_repo "$REPO_URL" "$REF" "$INSTALL_DIR"; then
      if [[ "$USER_SET_REPO" -eq 0 && -n "$FALLBACK_REPO_URL" && "$FALLBACK_REPO_URL" != "$REPO_URL" ]]; then
        warn "主源码源（$REPO_URL）拉取失败，正在自动切换备用源（$FALLBACK_REPO_URL）重试..."
        if ! clone_pies_repo "$FALLBACK_REPO_URL" "$REF" "$INSTALL_DIR"; then
          rm -rf "$INSTALL_DIR"
          fail "主源码源与备用源均克隆失败，请检查网络连接或手动指定 --repo 后重试。"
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
    fail "所有内置 Docker 镜像源均拉取失败。请检查网络或通过 PIES_DOCKER_REGISTRY=\"你的镜像源/\" 指定可用镜像站后重试。"
  fi
  DOCKER_REGISTRY="$RESOLVED_DOCKER_REGISTRY"
  if [[ "$DOCKER_REGISTRY_FALLBACK" -eq 1 ]]; then
    MIRROR_FALLBACK_APPLIED=1
    if [[ -n "$DOCKER_REGISTRY" && "$MIRROR" != "cn" ]]; then
      warn "直连 Docker Hub 失败，已自动切换国内加速源。"
      [[ -z "${PIES_PIP_INDEX_URL+x}" && -z "$PIP_INDEX_URL" ]] && PIP_INDEX_URL="$CN_PIP_INDEX_URL"
      [[ -z "${PIES_NPM_REGISTRY+x}" && -z "$NPM_REGISTRY" ]] && NPM_REGISTRY="$CN_NPM_REGISTRY"
      [[ -z "${PIES_DEBIAN_MIRROR+x}" && -z "$DEBIAN_MIRROR" ]] && DEBIAN_MIRROR="$CN_DEBIAN_MIRROR"
    fi
  fi
fi

POSTGRES_IMAGE="${DOCKER_REGISTRY}postgres:16-alpine"
info "3/5 检查并生成本地配置文件 (.env)..."
HAS_EXISTING_DB=0
if detect_existing_pg_db "$ABS_INSTALL_DIR/data/postgres" "$POSTGRES_IMAGE"; then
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
    DB_PASSWORD="${PIES_DB_PASSWORD:-pies_dev_password}"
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
  upsert_env_value "$ENV_FILE" "PIES_JOB_RUNNER_HOST_STAGE_ROOT" "$HOST_STAGE_ROOT"
  [[ -z "$(get_env_value "$ENV_FILE" "PIES_SECRET_KEY")" ]] && upsert_env_value "$ENV_FILE" "PIES_SECRET_KEY" "${PIES_SECRET_KEY:-$(random_hex 32)}"
  if [[ -z "$(get_env_value "$ENV_FILE" "PIES_DB_PASSWORD")" ]]; then
    if [[ "$HAS_EXISTING_DB" -eq 1 ]]; then
      upsert_env_value "$ENV_FILE" "PIES_DB_PASSWORD" "${PIES_DB_PASSWORD:-pies_dev_password}"
    else
      upsert_env_value "$ENV_FILE" "PIES_DB_PASSWORD" "${PIES_DB_PASSWORD:-$(random_hex 16)}"
    fi
  fi
  [[ -z "$(get_env_value "$ENV_FILE" "PIES_DB_NAME")" ]] && upsert_env_value "$ENV_FILE" "PIES_DB_NAME" "${PIES_DB_NAME:-pies}"
  [[ -z "$(get_env_value "$ENV_FILE" "PIES_DB_USER")" ]] && upsert_env_value "$ENV_FILE" "PIES_DB_USER" "${PIES_DB_USER:-pies}"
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

export PIES_PORT="$PORT"
export PIES_APP_URL="$APP_URL"
export PIES_JOB_RUNNER_HOST_STAGE_ROOT="$HOST_STAGE_ROOT"
export PIES_DOCKER_REGISTRY="$DOCKER_REGISTRY"
export PIES_PIP_INDEX_URL="$PIP_INDEX_URL"
export PIES_NPM_REGISTRY="$NPM_REGISTRY"
export PIES_DEBIAN_MIRROR="$DEBIAN_MIRROR"

ENV_ADMIN_PW="$(get_env_value "$ENV_FILE" "PIES_DEFAULT_ADMIN_PASSWORD")"
INIT_ADMIN_PW="${PIES_DEFAULT_ADMIN_PASSWORD:-${ENV_ADMIN_PW:-pies-admin-initial}}"

info "4/5 正在构建并启动 pIES 服务（首次启动需要联网构建基础环境与官方计算插件，约 2~5 分钟）..."
docker compose up -d --build --remove-orphans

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
    warn "等待 6 分钟后尚未检测到 /api/readyz 就绪，请查看日志：cd \"$ABS_INSTALL_DIR\" && docker compose logs --tail=80 backend job_runner"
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
echo "  安装版本：     ${INSTALLED_VERSION_LABEL}"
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
