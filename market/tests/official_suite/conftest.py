"""Assemble the official plugins in a temporary directory for pytest."""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

os.environ["IESPLAN_DB_URL"] = "sqlite+pysqlite://"
os.environ["IESPLAN_QUEUE"] = "memory"
os.environ.pop("IESPLAN_OFFICIAL_SUITE_DIR", None)


@pytest.fixture(autouse=True)
def _init_device_registry():
    from iesplan.devices import init_registry

    init_registry()
    yield


_THIS_DIR = Path(__file__).resolve().parent
MARKET_ROOT = _THIS_DIR.parents[1]
REPO_ROOT = MARKET_ROOT.parent
BACKEND_ROOT = REPO_ROOT / "backend"
BACKEND_TESTS_ROOT = BACKEND_ROOT / "tests"
OFFICIAL_SHARED_ROOT = MARKET_ROOT / "official_shared"

for _p in (
    str(OFFICIAL_SHARED_ROOT),
    str(MARKET_ROOT),
    str(BACKEND_ROOT),
    str(BACKEND_TESTS_ROOT),
    str(_THIS_DIR),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from pies_market.official_suite import assemble_official_plugin  # noqa: E402

_ASSEMBLE_TMP = Path(tempfile.mkdtemp(prefix="pies-official-suite-tests-"))
atexit.register(lambda: shutil.rmtree(_ASSEMBLE_TMP, ignore_errors=True))

OFFICIAL_PLUGIN_DIRS: dict[str, Path] = {}
for _name, _rel in (
    ("predictor_naive", "artifacts/ies/ies.predictor.naive/1.0.0"),
    ("generator_highs_milp", "artifacts/ies/ies.generator.highs_milp/1.0.0"),
    ("solver_highs", "artifacts/ies/ies.solver.highs/1.7.2"),
    ("evaluator_finance", "artifacts/ies/ies.evaluator.finance/1.0.0"),
):
    _dest = _ASSEMBLE_TMP / _name
    assemble_official_plugin(MARKET_ROOT / _rel, _dest, market_root=MARKET_ROOT)
    OFFICIAL_PLUGIN_DIRS[_name] = _dest

OFFICIAL_HIGHS_SOLVER_SCRIPT = OFFICIAL_PLUGIN_DIRS["solver_highs"] / "ies_highs_solver.py"
os.chmod(OFFICIAL_HIGHS_SOLVER_SCRIPT, 0o755)
os.environ["PIES_OFFICIAL_HIGHS_SOLVER"] = str(OFFICIAL_HIGHS_SOLVER_SCRIPT)

for _dir_key in ("predictor_naive", "solver_highs", "evaluator_finance", "generator_highs_milp"):
    _d = str(OFFICIAL_PLUGIN_DIRS[_dir_key])
    if _d not in sys.path:
        sys.path.insert(0, _d)


def _sigkill_spawn_child(conn: Any) -> None:
    """Test helper simulating abrupt child termination (e.g. OOM SIGKILL) before pipe send."""
    conn.close()
    os.kill(os.getpid(), 9)
