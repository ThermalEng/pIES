"""Gate 3 Replaceability test using a standalone zero-SDK `algorithm` plugin."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from pies_market._contracts import load_plugin_manifest, validate_stage_outputs

REPO_ROOT = Path(__file__).resolve().parents[4]
REF_PLUGIN_DIR = (
    REPO_ROOT / "market" / "artifacts" / "ies" / "ies.algorithm.economic_dispatch" / "1.0.0" / "plugin"
)


def test_gate3_reference_algorithm_runs_under_identical_stage_runner(tmp_path: Path) -> None:
    """Gate 3: An independent zero-SDK `algorithm` plugin replaces the pipeline via CLI."""
    assert REF_PLUGIN_DIR.is_dir(), f"Missing reference_algorithm dir: {REF_PLUGIN_DIR}"

    manifest = load_plugin_manifest(REF_PLUGIN_DIR / "plugin.yaml", check_compat=False)
    cmd = list(manifest["runtime"]["entrypoint"])
    if cmd and cmd[0] in ("python", "python3"):
        cmd[0] = sys.executable

    work_in = REF_PLUGIN_DIR / "tests" / "dispatch_loop" / "in"
    work_out = tmp_path / "out"
    work_out.mkdir(parents=True, exist_ok=True)

    proc = subprocess.run(
        cmd,
        cwd=REF_PLUGIN_DIR,
        env={
            **os.environ,
            "PIES_WORK_IN": str(work_in),
            "PIES_WORK_OUT": str(work_out),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    validate_stage_outputs("algorithm", work_out)
    actual = json.loads((work_out / "solution.json").read_text(encoding="utf-8"))
    expected = json.loads(
        (REF_PLUGIN_DIR / "tests" / "dispatch_loop" / "expected" / "solution.json").read_text(
            encoding="utf-8"
        )
    )
    assert actual == expected
