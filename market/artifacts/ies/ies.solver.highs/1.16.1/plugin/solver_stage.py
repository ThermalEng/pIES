"""Official `ies.solver.highs@1.16.1` stage plugin CLI emitting `ies.primal-solution@1.0.0`."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

HIGHS_SOLVER_SCRIPT = Path(__file__).resolve().with_name("ies_highs_solver.py")
SOLVER_REF = "ies.solver.highs@1.16.1"
_SOLVE_DOMAINS = frozenset(("original", "valid_relaxation", "restricted"))
_DEFAULT_TIME_LIMIT = 3600
_DEFAULT_SEED = 0


def _check_relative_path(raw: object, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
        raise ValueError(f"{field_name} must be a safe relative POSIX path: {raw!r}")
    p = PurePosixPath(raw)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        raise ValueError(f"{field_name} must not escape workspace: {raw!r}")
    return p.as_posix()


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_solver_bundle(work_in: Path) -> tuple[dict[str, Any], Path]:
    bundle_dir = work_in / "bundle"
    if not (bundle_dir / "bundle.yaml").is_file() and (work_in / "bundle.yaml").is_file():
        bundle_dir = work_in
    manifest_path = bundle_dir / "bundle.yaml"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Solver Bundle manifest not found under {work_in}")
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("bundle.yaml must parse to a YAML mapping")
    return manifest, bundle_dir


def _container_cpu_limit() -> int | None:
    """Return integer container CPU quota from cgroup v2/v1 when bounded, else None."""
    try:
        parts = Path("/sys/fs/cgroup/cpu.max").read_text(encoding="utf-8").strip().split()
        if len(parts) == 2 and parts[0] != "max":
            quota, period = int(parts[0]), int(parts[1])
            if quota > 0 and period > 0:
                return max(1, quota // period)
    except (OSError, ValueError):
        pass
    try:
        quota = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text(encoding="utf-8").strip())
        period = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text(encoding="utf-8").strip())
        if quota > 0 and period > 0:
            return max(1, quota // period)
    except (OSError, ValueError):
        pass
    return None


def _resolve_stage_threads(explicit_threads: int | None) -> int | None:
    """Clamp explicit threads to container CPU quota, or auto-size to that quota."""
    quota = _container_cpu_limit()
    if explicit_threads is not None:
        return min(explicit_threads, quota) if quota is not None else explicit_threads
    return quota


def _extract_runtime_options(work_in: Path) -> tuple[float, int, int | None]:
    """Read time_limit_seconds, seed, and threads from /work/in request/parameters/config."""
    time_limit: float = float(_DEFAULT_TIME_LIMIT)
    seed: int = _DEFAULT_SEED
    params: dict[str, Any] = {}

    req_path = work_in / "request.json"
    if req_path.is_file():
        req = _read_json(req_path)
        if isinstance(req, Mapping):
            if req.get("time_limit_seconds") is not None:
                time_limit = float(req["time_limit_seconds"])
            if req.get("seed") is not None:
                seed = int(req["seed"])
            if isinstance(req.get("parameters"), Mapping):
                params.update(req["parameters"])

    cfg_path = work_in / "calculation_config.json"
    if cfg_path.is_file():
        cfg = _read_json(cfg_path)
        if isinstance(cfg, Mapping):
            if cfg.get("time_limit_seconds") is not None:
                time_limit = float(cfg["time_limit_seconds"])
            if cfg.get("seed") is not None:
                seed = int(cfg["seed"])

    params_path = work_in / "parameters.json"
    if params_path.is_file():
        loaded_params = _read_json(params_path)
        if isinstance(loaded_params, Mapping):
            params.update(loaded_params)

    if not math.isfinite(time_limit) or time_limit <= 0:
        raise ValueError(f"Invalid solver time_limit_seconds: {time_limit!r}")
    if seed < 0:
        raise ValueError(f"Invalid solver seed: {seed!r}")

    threads_raw = params.get("threads")
    threads: int | None = None
    if threads_raw is not None:
        if isinstance(threads_raw, bool) or not isinstance(threads_raw, int) or threads_raw < 1:
            raise ValueError(f"Invalid solver threads parameter: {threads_raw!r}")
        threads = threads_raw
    return time_limit, seed, threads


def _parse_optional_float(raw: str, name: str) -> float | None:
    if raw == "none":
        return None
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"Non-finite {name} in HIGHS_SOLUTION_V1: {raw!r}")
    return val


def _map_math_status(
    model_status: str,
    has_feasible: bool,
    solve_domain: str,
    original_model_verified: bool,
) -> tuple[str, str]:
    if not original_model_verified:
        status = "numeric_failure" if model_status == "HighsModelStatus.kOptimal" else "not_solved"
        return status, "not_solved"
    if solve_domain == "restricted":
        if has_feasible:
            if model_status == "HighsModelStatus.kOptimal":
                return "feasible", "optimal"
            if model_status == "HighsModelStatus.kTimeLimit":
                return "feasible", "time_limit"
            return "feasible", "not_solved"
        if model_status == "HighsModelStatus.kTimeLimit":
            return "not_solved", "time_limit"
        return "not_solved", "not_solved"

    if model_status == "HighsModelStatus.kOptimal":
        return ("solved", "optimal") if has_feasible else ("numeric_failure", "not_solved")
    if model_status == "HighsModelStatus.kTimeLimit":
        return ("feasible" if has_feasible else "not_solved"), "time_limit"
    if model_status == "HighsModelStatus.kInfeasible":
        return "infeasible", "infeasible"
    if model_status == "HighsModelStatus.kUnbounded":
        if solve_domain == "valid_relaxation":
            return "not_solved", "not_solved"
        return "unbounded", "unbounded"
    return "not_solved", "not_solved"


def _write_primal_solution_streaming(
    out_path: Path,
    header_fields: Mapping[str, Any],
    primals: Iterator[float],
) -> Path:
    """Stream `ies.primal-solution@1.0.0` JSON without buffering all primal values in RAM."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as handle:
        handle.write("{")
        first = True
        for key, value in header_fields.items():
            if not first:
                handle.write(",")
            first = False
            handle.write(json.dumps(key, ensure_ascii=False))
            handle.write(":")
            handle.write(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
        handle.write(',"values":[')
        for idx, val in enumerate(primals):
            if not math.isfinite(val):
                raise ValueError(f"Non-finite primal value at column {idx}: {val!r}")
            if idx:
                handle.write(",")
            handle.write(repr(0.0 if val == 0.0 else float(val)))
        handle.write("]}\n")
    return out_path


def _stream_v1_solution_to_primal_json(
    sol_path: Path,
    out_path: Path,
    *,
    started_at: str | None = None,
    ended_at: str | None = None,
    elapsed_seconds: float | None = None,
    budget_exhausted: bool = False,
) -> Path:
    """Stream HIGHS_SOLUTION_V1 directly into 0-based `ies.primal-solution@1.0.0` JSON."""
    with sol_path.open("r", encoding="utf-8") as handle:
        first = handle.readline().rstrip("\r\n")
        if first != "HIGHS_SOLUTION_V1":
            raise ValueError(f"Expected HIGHS_SOLUTION_V1 header, got {first!r}")

        facts: dict[str, str] = {}
        for line in handle:
            stripped = line.rstrip("\r\n")
            if stripped == "primal:":
                break
            key, sep, value = stripped.partition(":")
            if not sep or not key.strip():
                raise ValueError(f"Malformed HIGHS_SOLUTION_V1 header line: {stripped!r}")
            facts[key.strip()] = value.strip()
        else:
            raise ValueError("HIGHS_SOLUTION_V1 missing 'primal:' section")

        for req in (
            "model_status",
            "has_feasible_solution",
            "objective_value",
            "best_bound",
            "relative_gap",
            "num_columns",
        ):
            if req not in facts:
                raise ValueError(f"HIGHS_SOLUTION_V1 missing required header {req!r}")

        model_status = facts["model_status"]
        raw_feasible = facts["has_feasible_solution"]
        if raw_feasible not in ("true", "false"):
            raise ValueError(f"Invalid has_feasible_solution: {raw_feasible!r}")
        raw_has_feasible = raw_feasible == "true"

        solve_domain = facts.get("solve_domain", "original")
        if solve_domain not in _SOLVE_DOMAINS:
            raise ValueError(f"Invalid solve_domain: {solve_domain!r}")

        raw_verified = facts.get("original_model_verified")
        if raw_verified is None:
            original_model_verified = solve_domain == "original"
        elif raw_verified in ("true", "false"):
            original_model_verified = raw_verified == "true"
        else:
            raise ValueError(f"Invalid original_model_verified: {raw_verified!r}")

        num_primal_rows = int(facts["num_columns"])
        column_count = int(facts.get("model_num_columns", facts["num_columns"]))
        raw_obj = _parse_optional_float(facts["objective_value"], "objective_value")
        raw_bound = _parse_optional_float(facts["best_bound"], "best_bound")
        raw_gap = _parse_optional_float(facts["relative_gap"], "relative_gap")

        math_status, termination_reason = _map_math_status(
            model_status,
            raw_has_feasible,
            solve_domain,
            original_model_verified,
        )
        publish_feasible = math_status in ("solved", "feasible") and original_model_verified
        if budget_exhausted:
            model_status = "HighsModelStatus.kTimeLimit"
            math_status = "feasible" if publish_feasible else "not_solved"
            termination_reason = "time_limit"
            raw_bound = raw_gap = None
        if publish_feasible and num_primal_rows != column_count:
            raise ValueError(
                f"HIGHS_SOLUTION_V1 primal count ({num_primal_rows}) != model column_count ({column_count})"
            )

        diagnostics: dict[str, Any] = {
            "model_status": model_status,
        }
        if "subdomain_status" in facts:
            diagnostics["subdomain_status"] = (
                None if facts["subdomain_status"] == "none" else facts["subdomain_status"]
            )
        if "subdomain_best_bound" in facts:
            diagnostics["subdomain_best_bound"] = _parse_optional_float(
                facts["subdomain_best_bound"], "subdomain_best_bound"
            )
        if "subdomain_relative_gap" in facts:
            diagnostics["subdomain_relative_gap"] = _parse_optional_float(
                facts["subdomain_relative_gap"], "subdomain_relative_gap"
            )

        receipt: dict[str, Any] = {
            "solver": SOLVER_REF,
            "solve_domain": solve_domain,
            "original_model_verified": original_model_verified,
            "solver_diagnostics": diagnostics,
        }
        if started_at is not None:
            receipt["started_at"] = started_at
        if ended_at is not None:
            receipt["ended_at"] = ended_at
        if elapsed_seconds is not None:
            receipt["elapsed_seconds"] = elapsed_seconds

        header_fields: dict[str, Any] = {
            "schema": "ies.primal-solution",
            "schema_version": "1.0.0",
            "math_status": math_status,
            "termination_reason": termination_reason,
            "has_feasible_solution": publish_feasible,
            "column_count": column_count,
            "objective_value": raw_obj if publish_feasible else None,
            "best_bound": None if solve_domain == "restricted" else raw_bound,
            "relative_gap": (
                None
                if (not publish_feasible or solve_domain == "restricted")
                else raw_gap
            ),
            "receipt": receipt,
        }

        def _iter_primals() -> Iterator[float]:
            if not publish_feasible:
                return
            expected_idx = 0
            for raw_line in handle:
                stripped = raw_line.rstrip("\r\n")
                if not stripped:
                    continue
                idx_str, sep, val_str = stripped.partition(":")
                if not sep:
                    raise ValueError(f"Malformed primal line in HIGHS_SOLUTION_V1: {stripped!r}")
                pos = int(idx_str.strip())
                if pos != expected_idx:
                    raise ValueError(
                        f"Non-sequential 0-based primal index: expected {expected_idx}, got {pos}"
                    )
                expected_idx += 1
                yield float(val_str.strip())

        return _write_primal_solution_streaming(out_path, header_fields, _iter_primals())


def run(work_in: Path, work_out: Path) -> None:
    """Execute bundled `ies_highs_solver.py` against `ies.solver-bundle@1.0.0` and emit `primal_solution.json`."""
    manifest, bundle_dir = _read_solver_bundle(work_in)

    declared_inputs = {
        _check_relative_path(item["path"], "bundle.inputs.path")
        for item in manifest.get("inputs", [])
    }
    if "input/problem.mps" not in declared_inputs or not (bundle_dir / "input/problem.mps").is_file():
        raise ValueError("Solver Bundle missing required input/problem.mps")

    declared_outputs = {
        _check_relative_path(item["path"], "bundle.outputs.path")
        for item in manifest.get("outputs", [])
    }
    if "output/primal_solution.json" not in declared_outputs:
        raise ValueError("Solver Bundle outputs must declare output/primal_solution.json")

    time_limit, seed, threads = _extract_runtime_options(work_in)

    arguments = [
        "input/problem.mps",
        "--solution_file",
        "tmp_out/solution.sol",
        "--time_limit",
        str(time_limit),
        "--random_seed",
        str(seed),
        "--report_model_columns",
        "true",
    ]
    if (
        "input/acceleration.json" in declared_inputs
        and (bundle_dir / "input/acceleration.json").is_file()
    ):
        arguments.extend(
            [
                "--acceleration_mode",
                "on_demand_mutex",
                "--acceleration_file",
                "input/acceleration.json",
            ]
        )
    resolved_threads = _resolve_stage_threads(threads)
    if resolved_threads is not None:
        arguments.extend(["--threads", str(resolved_threads)])

    run_dir = Path(tempfile.mkdtemp(prefix="ies-highs-run-"))
    try:
        os.symlink(str((bundle_dir / "input").resolve()), str(run_dir / "input"))
        tmp_out = run_dir / "tmp_out"
        tmp_out.mkdir()

        sol_path = tmp_out / "solution.sol"
        budget_exhausted = False
        try:
            proc = subprocess.run(
                [sys.executable, str(HIGHS_SOLVER_SCRIPT), *arguments],
                cwd=run_dir,
                env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp"},
                capture_output=True,
                text=True,
                check=False,
                timeout=time_limit,
            )
        except subprocess.TimeoutExpired as exc:
            # This is the plugin's own algorithmic deadline, not a container
            # timeout/cancellation/OOM. Only the child's atomically published
            # complete status is available; a pending write is never consumed.
            if not sol_path.is_file():
                raise
            if exc.stderr:
                err_text = (
                    exc.stderr.decode("utf-8", errors="replace")
                    if isinstance(exc.stderr, bytes)
                    else exc.stderr
                )
                sys.stderr.write(err_text)
                if not err_text.endswith("\n"):
                    sys.stderr.write("\n")
            budget_exhausted = True
            sys.stderr.write("ies-highs-solver: internal time budget exhausted\n")
        else:
            if proc.returncode != 0:
                raise RuntimeError(
                    f"ies-highs-solver failed with exit code {proc.returncode}: {proc.stderr.strip()}"
                )

        if not sol_path.is_file():
            raise ValueError("ies-highs-solver exited 0 without writing temporary solution file")

        _stream_v1_solution_to_primal_json(
            sol_path,
            work_out / "primal_solution.json",
            budget_exhausted=budget_exhausted,
        )
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)
    run(work_in, work_out)


if __name__ == "__main__":
    main()
