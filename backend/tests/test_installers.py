"""Offline checks for the one-click installers and ops CLI shipped with pIES."""

import codecs
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
RELEASE_COMPOSE = ROOT / "deploy" / "docker-compose.release.yml"
GITHUB = "https://github.com/ThermalEng/pIES"
GITEE = "https://gitee.com/api/v5/repos/ThermalEng/pIES"
GH_RELEASE = f"{GITHUB}/releases/latest"
CN_RELEASE = f"{GITEE}/releases/latest"
CN_TAGS = f"{GITEE}/tags?per_page=100"


@pytest.mark.parametrize("script_name", ["install.ps1", "pies-ops.ps1"])
def test_windows_scripts_utf8_bom_crlf(script_name):
    raw = (SCRIPTS / script_name).read_bytes()
    assert raw.startswith(codecs.BOM_UTF8)
    lines = raw.decode("utf-8-sig").splitlines(keepends=True)
    assert lines and all(line.endswith("\r\n") for line in lines)


def _link_minimal_tools(bin_dir: Path, names: tuple[str, ...]) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        resolved = shutil.which(name)
        if resolved:
            target = bin_dir / name
            if not target.exists():
                target.symlink_to(resolved)


def _read_env_file(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k] = v
    return data


def _run_shell(tmp_path, args, *, env=None, archive=False, terminal=None, redirect=True):
    # Only expose the tools needed up to the first clone or archive download.
    _link_minimal_tools(
        tmp_path,
        ("awk", "dirname", "grep", "head", "mkdir", "mktemp", "rm", "sed", "sort", "tail", "tr"),
    )
    probe = r"""
        docker() { return 0; }
        if [[ "$ARCHIVE" == 0 ]]; then
            git() { printf '%s\n' "$@" > clone.args; exit 0; }
        fi
        curl() {
            for url in "$@"; do
                case "$url" in
                    https://*) printf '%s\n' "$url" >> requests ;;
                    *) continue ;;
                esac
                case "$url" in
                    *.tar.gz) exit 0 ;;
                    https://github.com/*) response="$GH" ;;
                    */releases/latest) response="$CN" ;;
                    */tags\?*) response="$TAGS" ;;
                    *) return 1 ;;
                esac
                [[ -n "$response" ]] || return 1
                printf '%s\n' "$response"
            done
        }
        source "$1" "${@:2}"
    """
    subprocess.run(
        ["/bin/bash", "-c", probe, "probe", SCRIPTS / "install.sh", "--dir", "pIES", *args],
        cwd=tmp_path,
        env={
            "PATH": str(tmp_path),
            "ARCHIVE": str(int(archive)),
            "TMPDIR": str(tmp_path),
            "GH": "",
            "CN": "",
            "TAGS": "",
            **(env or {}),
        },
        stdin=terminal if terminal is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE if redirect else terminal,
        stderr=terminal if terminal is not None else subprocess.PIPE,
        check=True,
        timeout=5,
    )
    requests = tmp_path / "requests"
    return requests.read_text().splitlines() if requests.exists() else []


@pytest.mark.parametrize(
    ("args", "ref"),
    [
        (["--source"], "v2.0.0"),
        (["--branch", "master"], "master"),
        (["--branch", "master", "--tag", "v1.3.0"], "v1.3.0"),
    ],
)
def test_shell_installer_clone_ref(tmp_path, args, ref):
    requests = _run_shell(tmp_path, args)
    assert requests == ([GH_RELEASE, CN_RELEASE, CN_TAGS] if args == ["--source"] else [])
    clone = (tmp_path / "clone.args").read_text().splitlines()
    assert clone[clone.index("--branch") + 1] == ref


@pytest.mark.parametrize(
    ("args", "env", "path"),
    [
        (["--channel", "latest"], {"PIES_CHANNEL": "stable"}, "heads/master"),
        ([], {"PIES_CHANNEL": "latest"}, "heads/master"),
        (["--channel", "latest"], {"PIES_BRANCH": "feature/x"}, "heads/feature/x"),
        (["--source"], {"PIES_REF": "v2.3.0", "PIES_BRANCH": "dev"}, "tags/v2.3.0"),
        (["--source"], {"PIES_TAG": "v2.4.0", "PIES_REF": "v2.3.0"}, "tags/v2.4.0"),
        (["--branch", "dev"], {"PIES_TAG": "v2.4.0"}, "heads/dev"),
        (["--tag", "v2.1.0", "--branch", "dev"], {}, "tags/v2.1.0"),
    ],
)
def test_shell_installer_archive_precedence(tmp_path, args, env, path):
    assert _run_shell(tmp_path, args, env=env, archive=True) == [f"{GITHUB}/archive/refs/{path}.tar.gz"]


@pytest.mark.parametrize(
    ("mirror", "responses", "queries", "tag"),
    [
        ("global", {"GH": "location: /ThermalEng/pIES/releases/tag/v2.5.1\r"}, [GH_RELEASE], "v2.5.1"),
        ("global", {"CN": '{"tag_name": "v2.6.1"}'}, [GH_RELEASE, CN_RELEASE], "v2.6.1"),
        (
            "cn",
            {"TAGS": '[{"name":"v2.10.1"},{"name":"v3.0.0-rc1"},{"name":"v2.9.9"}]'},
            [CN_RELEASE, CN_TAGS],
            "v2.10.1",
        ),
        (
            "cn",
            {"GH": f"Location: {GITHUB}/releases/tag/v2.7.0\r", "TAGS": "[]"},
            [CN_RELEASE, CN_TAGS, GH_RELEASE],
            "v2.7.0",
        ),
        ("cn", {}, [CN_RELEASE, CN_TAGS, GH_RELEASE], "v2.0.0"),
    ],
)
def test_shell_installer_stable_archive(tmp_path, mirror, responses, queries, tag):
    base = (
        f"{GITHUB}/archive/refs/tags"
        if mirror == "global"
        else "https://gitee.com/ThermalEng/pIES/repository/archive"
    )
    args = ["--mirror", mirror, "--channel", "stable"]
    requests = _run_shell(tmp_path, args, env={"PIES_CHANNEL": "latest", **responses}, archive=True)
    assert requests == [*queries, f"{base}/{tag}.tar.gz"]


@pytest.mark.parametrize(
    ("env", "redirect", "expected"),
    [
        ({}, False, "master"),
        ({"CI": "true"}, False, "v2.0.0"),
        ({"PIES_NON_INTERACTIVE": "1"}, False, "v2.0.0"),
        ({}, True, "v2.0.0"),
    ],
)
def test_shell_installer_terminal_choice(tmp_path, env, redirect, expected):
    # Preload option 2. Only an interactive session with a visible prompt should consume it.
    master, slave = os.openpty()
    try:
        os.write(master, b"2\n")
        _run_shell(tmp_path, ["--source"], env=env, terminal=slave, redirect=redirect)
    finally:
        os.close(slave)
        os.close(master)
    clone = (tmp_path / "clone.args").read_text().splitlines()
    assert clone[clone.index("--branch") + 1] == expected


def _prepare_image_installer_env(tmp_path: Path, *, allow_prefix: str, release_tag: str = "v2.0.0"):
    bin_dir = tmp_path / "bin"
    _link_minimal_tools(
        bin_dir,
        (
            "awk",
            "basename",
            "bash",
            "cat",
            "chmod",
            "cp",
            "cut",
            "date",
            "dirname",
            "env",
            "find",
            "grep",
            "head",
            "ls",
            "mkdir",
            "mktemp",
            "mv",
            "od",
            "printf",
            "rm",
            "sed",
            "sha256sum",
            "sleep",
            "sort",
            "tail",
            "tar",
            "tr",
            "uname",
            "wc",
        ),
    )
    log_file = tmp_path / "docker.log"
    docker_stub = bin_dir / "docker"
    docker_stub.write_text(
        f"""#!/bin/bash
echo "DOCKER $*" >> "{log_file}"
case "$1" in
  info) exit 0 ;;
  compose)
    case "$2" in
      version) echo "Docker Compose version v2.29.0"; exit 0 ;;
      pull)
        echo "PULL VERSION=$PIES_VERSION PREFIX=$PIES_IMAGE_PREFIX INFRA=$PIES_INFRA_PREFIX" >> "{log_file}"
        [[ "${{PIES_IMAGE_PREFIX:-}}" == "{allow_prefix}" ]] || exit 1
        exit 0 ;;
      up)
        echo "UP VERSION=${{PIES_VERSION:-}} PREFIX=${{PIES_IMAGE_PREFIX:-}}" >> "{log_file}"
        exit 0 ;;
    esac
    exit 0 ;;
  image|manifest|pull) exit 1 ;;
  inspect)
    if [[ "$*" == *"fun.maopao.pies.release-tag"* ]]; then
      echo "{release_tag}"
      exit 0
    fi
    exit 0 ;;
  tag) exit 0 ;;
esac
exit 0
""",
        encoding="utf-8",
    )
    docker_stub.chmod(0o755)

    curl_stub = bin_dir / "curl"
    curl_stub.write_text(
        f"""#!/bin/bash
out=""
url=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    https://*) url="$1"; shift ;;
    *) shift ;;
  esac
done
case "$url" in
  *docker-compose.release.yml) cp "{RELEASE_COMPOSE}" "$out"; exit 0 ;;
  *scripts/pies-ops.sh) cp "{SCRIPTS / "pies-ops.sh"}" "$out"; exit 0 ;;
esac
exit 1
""",
        encoding="utf-8",
    )
    curl_stub.chmod(0o755)

    # Copy install.sh outside the repo so LOCAL_SOURCE_REPO is empty (pure remote image install).
    installer = tmp_path / "install.sh"
    shutil.copy2(SCRIPTS / "install.sh", installer)
    return bin_dir, installer, log_file


def test_shell_installer_image_mode_cn_fallback_version_pin_and_rerun(tmp_path):
    tcr_prefix = "ccr.ccs.tencentyun.com/pies"
    acr_prefix = "crpi-ty6fp8mdtqs2ifv2.cn-hangzhou.personal.cr.aliyuncs.com/pies"
    bin_dir, installer, log_file = _prepare_image_installer_env(
        tmp_path, allow_prefix=acr_prefix, release_tag="v2.0.0"
    )
    deploy_dir = tmp_path / "pies-cn"
    subprocess.run(
        ["/bin/bash", str(installer), "--dir", str(deploy_dir), "--no-wait", "--port", "9080"],
        cwd=tmp_path,
        env={"PATH": str(bin_dir), "PIES_MIRROR": "cn", "TMPDIR": str(tmp_path)},
        check=True,
        timeout=10,
    )

    env_map = _read_env_file(deploy_dir / ".env")
    assert env_map["PIES_PORT"] == "9080"
    assert env_map["PIES_APP_URL"] == "http://localhost:9080"
    assert env_map["PIES_MIRROR"] == "cn"
    assert env_map["PIES_IMAGE_PREFIX"] == acr_prefix
    assert env_map["PIES_INFRA_PREFIX"] == f"{acr_prefix}/"
    assert env_map["PIES_VERSION"] == "v2.0.0"
    assert env_map["PIES_PIP_INDEX_URL"] == "https://mirrors.aliyun.com/pypi/simple"
    assert env_map["PIES_AUTO_UPGRADE_ENABLED"] == "true"
    assert env_map["PIES_HOST_DEPLOY_DIR"] == str(deploy_dir)
    assert env_map["PIES_JOB_RUNNER_HOST_STAGE_ROOT"] == str(deploy_dir / "data" / "stages")

    log_text = log_file.read_text(encoding="utf-8")
    assert [line for line in log_text.splitlines() if line.startswith("PULL ")] == [
        f"PULL VERSION=latest PREFIX={tcr_prefix} INFRA={tcr_prefix}/",
        f"PULL VERSION=latest PREFIX={acr_prefix} INFRA={acr_prefix}/",
    ]
    assert f"UP VERSION=v2.0.0 PREFIX={acr_prefix}" in log_text
    for img in ("pies-backend", "pies-web", "pies-job-runner", "pies-plugin-base"):
        assert f"DOCKER tag {acr_prefix}/{img}:latest {acr_prefix}/{img}:v2.0.0" in log_text

    # Re-running to change only port without --tag must preserve pinned PIES_VERSION.
    log_file.write_text("", encoding="utf-8")
    subprocess.run(
        ["/bin/bash", str(installer), "--dir", str(deploy_dir), "--no-wait", "--port", "9081"],
        cwd=tmp_path,
        env={"PATH": str(bin_dir), "PIES_MIRROR": "cn", "TMPDIR": str(tmp_path)},
        check=True,
        timeout=10,
    )
    env_map2 = _read_env_file(deploy_dir / ".env")
    assert env_map2["PIES_PORT"] == "9081"
    assert env_map2["PIES_APP_URL"] == "http://localhost:9081"
    assert env_map2["PIES_VERSION"] == "v2.0.0"
    assert "PULL VERSION=v2.0.0" in log_file.read_text(encoding="utf-8")


def test_shell_installer_image_mode_global_fallback_and_custom_infra_prefix(tmp_path):
    hub_prefix = "docker.io/wcysylmc666"
    bin_dir, installer, log_file = _prepare_image_installer_env(
        tmp_path, allow_prefix=hub_prefix, release_tag="v2.1.0"
    )
    deploy_global = tmp_path / "pies-global"
    subprocess.run(
        ["/bin/bash", str(installer), "--dir", str(deploy_global), "--no-wait"],
        cwd=tmp_path,
        env={"PATH": str(bin_dir), "TMPDIR": str(tmp_path)},
        check=True,
        timeout=10,
    )
    env_global = _read_env_file(deploy_global / ".env")
    assert env_global["PIES_MIRROR"] == "global"
    assert env_global["PIES_IMAGE_PREFIX"] == hub_prefix
    assert env_global["PIES_INFRA_PREFIX"] == ""
    assert env_global["PIES_VERSION"] == "v2.1.0"
    log_text = log_file.read_text(encoding="utf-8")
    assert [line for line in log_text.splitlines() if line.startswith("PULL ")] == [
        "PULL VERSION=latest PREFIX=ghcr.io/thermaleng INFRA=",
        f"PULL VERSION=latest PREFIX={hub_prefix} INFRA=",
    ]
    assert f"UP VERSION=v2.1.0 PREFIX={hub_prefix}" in log_text

    bin_dir, installer, _ = _prepare_image_installer_env(
        tmp_path / "custom", allow_prefix="my.reg.local/pies"
    )
    deploy_custom = tmp_path / "pies-custom"
    subprocess.run(
        ["/bin/bash", str(installer), "--dir", str(deploy_custom), "--no-wait", "--tag", "v2.0.0"],
        cwd=tmp_path,
        env={
            "PATH": str(bin_dir),
            "TMPDIR": str(tmp_path),
            "PIES_IMAGE_PREFIX": "my.reg.local/pies/",
            "PIES_INFRA_PREFIX": "my.reg.local/pies",
        },
        check=True,
        timeout=10,
    )
    env_custom = _read_env_file(deploy_custom / ".env")
    assert env_custom["PIES_IMAGE_PREFIX"] == "my.reg.local/pies"
    assert env_custom["PIES_INFRA_PREFIX"] == "my.reg.local/pies/"
    assert env_custom["PIES_VERSION"] == "v2.0.0"


def test_pies_ops_image_mode_upgrade_guard_pin_and_rollback(tmp_path):
    bin_dir = tmp_path / "bin"
    _link_minimal_tools(
        bin_dir,
        (
            "awk",
            "basename",
            "bash",
            "cat",
            "chmod",
            "cp",
            "cut",
            "date",
            "dirname",
            "env",
            "find",
            "grep",
            "gunzip",
            "gzip",
            "head",
            "ls",
            "mkdir",
            "mktemp",
            "mv",
            "printf",
            "rm",
            "sed",
            "sha256sum",
            "sleep",
            "sort",
            "tail",
            "tar",
            "tr",
            "uname",
            "wc",
        ),
    )
    assert not (bin_dir / "git").exists()

    deploy_dir = tmp_path / "pies-deploy"
    (deploy_dir / "scripts").mkdir(parents=True)
    (deploy_dir / "backups").mkdir(parents=True)
    (deploy_dir / "data" / "stages").mkdir(parents=True)
    shutil.copy2(RELEASE_COMPOSE, deploy_dir / "docker-compose.yml")
    ops_script = deploy_dir / "scripts" / "pies-ops.sh"
    shutil.copy2(SCRIPTS / "pies-ops.sh", ops_script)
    ops_script.chmod(0o755)

    # Intentionally omit PIES_IMAGE_PREFIX to verify default ghcr.io/thermaleng fallback.
    (deploy_dir / ".env").write_text(
        "\n".join(
            [
                "PIES_PORT=8080",
                "PIES_DB_NAME=pies",
                "PIES_DB_USER=pies",
                "PIES_DB_PASSWORD=secret",
                "PIES_SECRET_KEY=secretkey",
                "PIES_DEFAULT_ADMIN_PASSWORD=adminpass",
                "PIES_VERSION=v2.0.0",
                f"PIES_HOST_DEPLOY_DIR={deploy_dir}",
                f"PIES_JOB_RUNNER_HOST_STAGE_ROOT={deploy_dir / 'data' / 'stages'}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    ops_log = tmp_path / "ops.log"
    python_bin = shutil.which("python3")
    docker_stub = bin_dir / "docker"
    docker_stub.write_text(
        f"""#!/bin/bash
echo "DOCKER $*" >> "{ops_log}"
if [[ "$1" == "compose" ]]; then
  shift
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -p|-f|--env-file) shift 2 ;;
      *) break ;;
    esac
  done
  sub="$1"; shift || true
  echo "COMPOSE $sub $* [ENV PIES_VERSION=${{PIES_VERSION:-<unset>}}]" >> "{ops_log}"
  case "$sub" in
    version) echo "Docker Compose version v2.29.0"; exit 0 ;;
    ps) echo "cid_${{@: -1}}"; exit 0 ;;
    stop|pull|up) exit 0 ;;
    build) echo "ERROR_BUILD_CALLED" >> "{ops_log}"; exit 99 ;;
    exec)
      [[ "$1" == "-T" ]] && shift
      svc="$1"; shift
      cmd="$1"; shift || true
      case "$svc:$cmd" in
        postgres:pg_isready|redis:redis-cli) exit 0 ;;
        postgres:pg_dump) printf "PGDMP-FAKE-DUMP\\n"; exit 0 ;;
        postgres:pg_restore) printf "SELECT 1;\\n"; exit 0 ;;
        postgres:psql)
          if [[ "$*" == *"schema_migrations"* ]]; then printf "0001_init\\n"
          elif [[ "$*" == *"information_schema.tables"* ]]; then printf "3\\n"
          fi
          exit 0 ;;
        backend:python3)
          if [[ "$*" == *"__version__"* ]]; then echo "${{MOCK_RUNNING_VER:-2.0.0}}"; exit 0
          elif [[ "$*" == *"readyz"* ]]; then exit 0
          fi
          exit 0 ;;
      esac
      exit 0 ;;
    run)
      mount_src=""; mount_dst=""; entry=""
      args=("$@")
      i=0
      while (( i < ${{#args[@]}} )); do
        case "${{args[$i]}}" in
          -v)
            spec="${{args[$((i+1))]}}"
            mount_src="${{spec%%:*}}"
            rest="${{spec#*:}}"
            mount_dst="${{rest%%:*}}"
            i=$((i+2)) ;;
          --entrypoint)
            entry="${{args[$((i+1))]}}"
            i=$((i+2)) ;;
          *) i=$((i+1)) ;;
        esac
      done
      if [[ "$entry" == "python3" ]]; then
        code="${{args[$((${{#args[@]}}-1))]}}"
        [[ -n "$mount_src" && -n "$mount_dst" ]] && code="${{code//${{mount_dst}}/${{mount_src}}}}"
        "{python_bin}" -c "$code"
        exit $?
      elif [[ "$entry" == "sh" ]]; then
        code="${{args[$((${{#args[@]}}-1))]}}"
        if [[ "$code" == *"tar -C /data -czf - objects"* ]]; then
          tmpd="$(mktemp -d)"
          mkdir -p "$tmpd/objects"
          echo "obj" > "$tmpd/objects/sample.txt"
          tar -C "$tmpd" -czf - objects
          rm -rf "$tmpd"
          exit 0
        else
          cat >/dev/null
          exit 0
        fi
      fi
      exit 0 ;;
  esac
  exit 0
fi

case "$1" in
  inspect)
    if [[ "$*" == *"fun.maopao.pies.min-upgrade-from"* ]]; then
      echo "${{MOCK_MIN_UPGRADE_FROM:-2.0.0}}"
      exit 0
    elif [[ "$*" == *"fun.maopao.pies.release-tag"* ]]; then
      echo "${{MOCK_RELEASE_TAG:-v2.1.0}}"
      exit 0
    elif [[ "$*" == *"{{{{.Config.Image}}}}|{{{{.Image}}}}"* ]]; then
      cid="${{@: -1}}"
      svc="${{cid#cid_}}"
      echo "ghcr.io/thermaleng/pies-${{svc}}:v2.0.0|sha256:old_${{svc}}"
      exit 0
    fi
    exit 0 ;;
  image)
    if [[ "$2" == "inspect" ]]; then
      if [[ "${{MOCK_ROLLBACK_IMAGES_MISSING:-0}}" == "1" && "$3" == pies-rollback-* ]]; then
        exit 1
      fi
      exit 0
    fi
    exit 0 ;;
  tag) exit 0 ;;
esac
exit 0
""",
        encoding="utf-8",
    )
    docker_stub.chmod(0o755)

    def run_ops(*args, extra_env=None, check=True):
        return subprocess.run(
            ["/bin/bash", str(ops_script), *args],
            cwd=deploy_dir,
            env={"PATH": str(bin_dir), "TMPDIR": str(tmp_path), **(extra_env or {})},
            capture_output=True,
            text=True,
            check=check,
            timeout=15,
        )

    # 1. Missing --tag and --branch must fail in image mode.
    assert run_ops("upgrade", check=False).returncode != 0
    assert run_ops("upgrade", "--branch", "master", check=False).returncode != 0

    # 2. min-upgrade-from guard must block BEFORE stopping any services (even without PIES_IMAGE_PREFIX).
    ops_log.write_text("", encoding="utf-8")
    blocked = run_ops(
        "upgrade",
        "--tag",
        "v2.2.0",
        extra_env={"MOCK_RUNNING_VER": "2.0.0", "MOCK_MIN_UPGRADE_FROM": "2.1.0"},
        check=False,
    )
    assert blocked.returncode != 0
    assert "COMPOSE stop" not in ops_log.read_text(encoding="utf-8")

    # 3. Upgrade --tag latest pins to v2.1.0 and overrides any stale exported PIES_VERSION env var.
    ops_log.write_text("", encoding="utf-8")
    run_ops(
        "upgrade",
        "--tag",
        "latest",
        extra_env={
            "PIES_VERSION": "v2.0.0",
            "MOCK_RUNNING_VER": "2.0.0",
            "MOCK_MIN_UPGRADE_FROM": "2.0.0",
            "MOCK_RELEASE_TAG": "v2.1.0",
        },
    )
    assert _read_env_file(deploy_dir / ".env")["PIES_VERSION"] == "v2.1.0"
    state = json.loads((deploy_dir / "backups" / "state" / "last-upgrade.json").read_text(encoding="utf-8"))
    assert state["mode"] == "image"
    assert state["prev_pies_version"] == "v2.0.0"
    upgrade_log = ops_log.read_text(encoding="utf-8")
    assert "COMPOSE up -d --remove-orphans [ENV PIES_VERSION=v2.1.0]" in upgrade_log
    expected_tag = "DOCKER tag ghcr.io/thermaleng/pies-backend:latest ghcr.io/thermaleng/pies-backend:v2.1.0"
    assert expected_tag in upgrade_log

    # 4. Rollback reuses local pies-rollback-* tags without pull/build and overrides stale PIES_VERSION.
    ops_log.write_text("", encoding="utf-8")
    run_ops("rollback", "--yes", extra_env={"PIES_VERSION": "v2.1.0"})
    assert _read_env_file(deploy_dir / ".env")["PIES_VERSION"] == "v2.0.0"
    rb_log = ops_log.read_text(encoding="utf-8")
    assert "COMPOSE pull" not in rb_log
    assert "ERROR_BUILD_CALLED" not in rb_log
    assert "COMPOSE up -d [ENV PIES_VERSION=v2.0.0]" in rb_log

    # 5. Rollback with missing local pies-rollback-* pulls instead of building.
    ops_log.write_text("", encoding="utf-8")
    run_ops("rollback", "--yes", extra_env={"MOCK_ROLLBACK_IMAGES_MISSING": "1", "PIES_VERSION": "v2.1.0"})
    rb_pull_log = ops_log.read_text(encoding="utf-8")
    assert "COMPOSE pull  [ENV PIES_VERSION=v2.0.0]" in rb_pull_log
    assert "ERROR_BUILD_CALLED" not in rb_pull_log


def test_shell_installer_docker_preflight_guidance_non_interactive(tmp_path):
    bin_dir = tmp_path / "bin"
    _link_minimal_tools(
        bin_dir,
        ("awk", "dirname", "grep", "head", "mkdir", "mktemp", "rm", "sed", "sort", "tail", "tr", "uname"),
    )
    assert not (bin_dir / "docker").exists()

    def run_install(*, extra_env=None, terminal=None):
        return subprocess.run(
            ["/bin/bash", str(SCRIPTS / "install.sh"), "--dir", str(tmp_path / "pIES")],
            cwd=tmp_path,
            env={"PATH": str(bin_dir), "TMPDIR": str(tmp_path), **(extra_env or {})},
            stdin=terminal if terminal is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=5,
        )

    # 1. Missing docker in non-interactive mode (including PTY + PIES_NON_INTERACTIVE=1) prints guidance and exits.
    master, slave = os.openpty()
    try:
        res_missing = run_install(extra_env={"PIES_NON_INTERACTIVE": "1"}, terminal=slave)
    finally:
        os.close(slave)
        os.close(master)
    combined_missing = res_missing.stdout + res_missing.stderr
    assert res_missing.returncode != 0
    assert "linuxmirrors.cn/docker.sh" in combined_missing
    assert "get.docker.com" in combined_missing

    # 2. docker info failure prints service start and docker group guidance without blocking.
    docker_stub = bin_dir / "docker"
    docker_stub.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    docker_stub.chmod(0o755)
    res_info = run_install()
    combined_info = res_info.stdout + res_info.stderr
    assert res_info.returncode != 0
    assert "systemctl start docker" in combined_info
    assert "usermod -aG docker" in combined_info

    # 3. docker compose version failure prints Compose v2 one-click guidance.
    docker_stub.write_text(
        '#!/bin/bash\nif [[ "$1" == "info" ]]; then exit 0; fi\nexit 1\n',
        encoding="utf-8",
    )
    res_compose = run_install()
    combined_compose = res_compose.stdout + res_compose.stderr
    assert res_compose.returncode != 0
    assert "Docker Compose v2" in combined_compose
    assert "linuxmirrors.cn/docker.sh" in combined_compose

