"""Official `ies.evaluator.finance@1.0.0` forward financial evaluator CLI (zero SDK)."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from forward_evaluator import evaluate_forward_finance


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def run(work_in: Path, work_out: Path) -> None:
    """Evaluate `ies.engineering-solution@1.0.0` against normalized `/work/in/request.json`."""
    solution = _read_json(work_in / "solution.json")
    if not isinstance(solution, Mapping):
        raise ValueError("evaluator_finance /work/in/solution.json must be a JSON object")
    summary = solution.get("solver_summary") or {}
    if not summary.get("has_feasible_solution"):
        raise ValueError(
            "ies.evaluator.finance cannot evaluate non-feasible engineering solution "
            f"(math_status={summary.get('math_status')!r})"
        )

    request_raw = _read_json(work_in / "request.json")
    if not isinstance(request_raw, Mapping):
        raise ValueError("evaluator_finance /work/in/request.json must be a JSON object")

    fin_eval = evaluate_forward_finance(solution, request_raw, work_in=work_in)

    work_out.mkdir(parents=True, exist_ok=True)
    (work_out / "financial_evaluation.json").write_text(
        json.dumps(fin_eval, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    run(work_in, work_out)


if __name__ == "__main__":
    main()
