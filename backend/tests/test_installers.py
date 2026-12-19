"""Offline checks for the one-click installers shipped with pIES."""

import codecs
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def test_windows_installer_utf8_bom_crlf():
    raw = (SCRIPTS / "install.ps1").read_bytes()
    assert raw.startswith(codecs.BOM_UTF8)
    lines = raw.decode("utf-8-sig").splitlines(keepends=True)
    assert lines and all(line.endswith("\r\n") for line in lines)


@pytest.mark.parametrize(
    ("args", "ref"),
    [
        ([], "v2.0.0"),
        (["--branch", "master"], "master"),
        (["--branch", "master", "--tag", "v1.3.0"], "v1.3.0"),
    ],
)
def test_shell_installer_clone_ref(tmp_path, args, ref):
    # Stop at the first clone, before downloading or starting any services.
    probe = """
        docker() { return 0; }
        git() { printf '%s\\n' "$@" > clone.args; exit 0; }
        source "$1" "${@:2}"
    """
    subprocess.run(
        ["bash", "-c", probe, "probe", SCRIPTS / "install.sh", "--dir", "pIES", *args],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin"},
        check=True,
    )
    clone = (tmp_path / "clone.args").read_text().splitlines()
    assert clone[clone.index("--branch") + 1] == ref
