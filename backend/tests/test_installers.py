"""Offline checks for the one-click installers shipped with pIES."""

import codecs
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
GITHUB = "https://github.com/ThermalEng/pIES"
GITEE = "https://gitee.com/api/v5/repos/ThermalEng/pIES"
GH_RELEASE = f"{GITHUB}/releases/latest"
CN_RELEASE = f"{GITEE}/releases/latest"
CN_TAGS = f"{GITEE}/tags?per_page=100"


def test_windows_installer_utf8_bom_crlf():
    raw = (SCRIPTS / "install.ps1").read_bytes()
    assert raw.startswith(codecs.BOM_UTF8)
    lines = raw.decode("utf-8-sig").splitlines(keepends=True)
    assert lines and all(line.endswith("\r\n") for line in lines)


def _run_shell(tmp_path, args, *, env=None, archive=False, terminal=None, redirect=True):
    # Only expose the tools needed up to the first clone or archive download.
    for name in ("awk", "dirname", "grep", "head", "mkdir", "mktemp", "rm", "sed", "sort", "tail", "tr"):
        (tmp_path / name).symlink_to(shutil.which(name))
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
        ([], "v2.0.0"),
        (["--branch", "master"], "master"),
        (["--branch", "master", "--tag", "v1.3.0"], "v1.3.0"),
    ],
)
def test_shell_installer_clone_ref(tmp_path, args, ref):
    requests = _run_shell(tmp_path, args)
    assert requests == ([GH_RELEASE, CN_RELEASE, CN_TAGS] if not args else [])
    clone = (tmp_path / "clone.args").read_text().splitlines()
    assert clone[clone.index("--branch") + 1] == ref


@pytest.mark.parametrize(
    ("args", "env", "path"),
    [
        (["--channel", "latest"], {"PIES_CHANNEL": "stable"}, "heads/master"),
        ([], {"PIES_CHANNEL": "latest"}, "heads/master"),
        (["--channel", "latest"], {"PIES_BRANCH": "feature/x"}, "heads/feature/x"),
        ([], {"PIES_REF": "v2.3.0", "PIES_BRANCH": "dev"}, "tags/v2.3.0"),
        ([], {"PIES_TAG": "v2.4.0", "PIES_REF": "v2.3.0"}, "tags/v2.4.0"),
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
        _run_shell(tmp_path, [], env=env, terminal=slave, redirect=redirect)
    finally:
        os.close(slave)
        os.close(master)
    clone = (tmp_path / "clone.args").read_text().splitlines()
    assert clone[clone.index("--branch") + 1] == expected
