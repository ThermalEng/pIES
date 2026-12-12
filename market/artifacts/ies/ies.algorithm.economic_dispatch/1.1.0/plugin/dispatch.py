"""Reference iterative economic dispatch algorithm CLI (`ies.algorithm.economic_dispatch@1.1.0`)."""

from __future__ import annotations

import csv
import json
import math
import os
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

PLUGIN_REF = "ies.algorithm.economic_dispatch@1.1.0"
_REG_QUAD = 0.0005
_POINT_COUNTS = {
    "15min": (35040, 35136),
    "30min": (17520, 17568),
    "1h": (8760, 8784),
}
_RESOLUTION_HOURS = {
    "15min": 0.25,
    "30min": 0.5,
    "1h": 1.0,
}


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _check_relative_path(raw: object, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\\" in raw:
        raise ValueError(f"{label} must be a safe relative POSIX path: {raw!r}")
    rel = PurePosixPath(raw)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise ValueError(f"{label} escapes workspace: {raw!r}")
    return rel.as_posix()


def _load_stage_parameters(work_in: Path, request: Mapping[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {}
    calc_cfg = request.get("calculation_config")
    if isinstance(calc_cfg, Mapping):
        opts = calc_cfg.get("options")
        if isinstance(opts, Mapping) and isinstance(opts.get("algorithm"), Mapping):
            params.update(opts["algorithm"])
    if isinstance(request.get("parameters"), Mapping):
        params.update(request["parameters"])
    params_path = work_in / "parameters.json"
    if params_path.is_file():
        raw_params = _read_json(params_path)
        if isinstance(raw_params, Mapping):
            if set(raw_params.keys()) == {"parameters"} and isinstance(raw_params["parameters"], Mapping):
                params.update(raw_params["parameters"])
            else:
                params.update(raw_params)
    return params


def _horizon_point_count(resolution: str, start_year: int, years: int) -> int:
    normal, leap = _POINT_COUNTS[resolution]
    total = 0
    for offset in range(years):
        yr = start_year + offset
        is_leap = yr % 4 == 0 and (yr % 100 != 0 or yr % 400 == 0)
        total += leap if is_leap else normal
    return total


def _step_hours(request: Mapping[str, Any], doc: Mapping[str, Any]) -> float:
    time_axis = request.get("time_axis")
    if isinstance(time_axis, Mapping) and time_axis.get("step_hours") is not None:
        return float(time_axis["step_hours"])
    baseline = doc.get("project_baseline") or {}
    if isinstance(baseline, Mapping) and baseline.get("step_duration") is not None:
        return float(baseline["step_duration"])
    res = str(baseline.get("resolution") or "1h") if isinstance(baseline, Mapping) else "1h"
    return _RESOLUTION_HOURS.get(res, 1.0)


def _read_single_value_csv(csv_path: Path) -> list[float]:
    lines = csv_path.read_text(encoding="utf-8-sig").splitlines()
    out: list[float] = []
    started = False
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not started and stripped.lower() == "value":
            started = True
            continue
        started = True
        val = float(stripped.split(",", 1)[0].strip())
        if not math.isfinite(val):
            raise ValueError(f"Non-finite value in {csv_path}: {val!r}")
        out.append(val)
    return out


_POWER_KW_SCALE = {
    "w": 1e-3,
    "kw": 1.0,
    "kwp": 1.0,
    "mw": 1e3,
    "mwp": 1e3,
    "gw": 1e6,
}
_ENERGY_KWH_SCALE = {
    "j": 1.0 / 3_600_000.0,
    "kj": 1.0 / 3_600.0,
    "mj": 1.0 / 3.6,
    "gj": 1_000.0 / 3.6,
    "wh": 1e-3,
    "kwh": 1.0,
    "mwh": 1e3,
    "gwh": 1e6,
}


def _convert_series_scale(src_unit: str, dst_unit: str, step_hours: float) -> float:
    src = src_unit.strip().lower()
    dst = dst_unit.strip().lower()
    if not src or src == dst:
        return 1.0
    if src in _POWER_KW_SCALE and dst in _POWER_KW_SCALE:
        return _POWER_KW_SCALE[src] / _POWER_KW_SCALE[dst]
    if src in _ENERGY_KWH_SCALE and dst in _POWER_KW_SCALE:
        return _ENERGY_KWH_SCALE[src] / (step_hours * _POWER_KW_SCALE[dst])
    if src in _POWER_KW_SCALE and dst in _ENERGY_KWH_SCALE:
        return (_POWER_KW_SCALE[src] * step_hours) / _ENERGY_KWH_SCALE[dst]
    if src in _ENERGY_KWH_SCALE and dst in _ENERGY_KWH_SCALE:
        return _ENERGY_KWH_SCALE[src] / _ENERGY_KWH_SCALE[dst]
    raise ValueError(f"Incompatible CSV unit {src_unit!r} for target unit {dst_unit!r}")


def _project_csv_column(
    csv_path: Path,
    iface_id: str,
    *,
    explicit_column: str | None = None,
    target_unit: str = "kW",
    step_hours: float = 1.0,
) -> list[float]:
    lines = csv_path.read_bytes().decode("utf-8-sig").splitlines()
    meta_units: dict[str, str] = {}
    fallback_unit: str | None = None
    header_idx: int | None = None
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            body = stripped[1:].strip()
            if ":" in body:
                key, _, val = body.partition(":")
                key = key.strip().lower()
                val = val.strip()
                if key.startswith("unit.") and len(key) > 5:
                    meta_units[key[5:]] = val
                elif key == "unit":
                    fallback_unit = val
            continue
        header_idx = idx
        break
    if header_idx is None:
        raise ValueError(f"Empty CSV resource file: {csv_path}")
    rows = list(csv.reader(lines[header_idx:]))
    header = [cell.strip().lower() for cell in rows[0]]
    data_cols = [c for c in header if c != "step"]
    if not data_cols:
        raise ValueError(f"CSV file {csv_path} contains no data columns")
    if explicit_column is not None and explicit_column.strip():
        col_name = explicit_column.strip().lower()
        if col_name not in data_cols:
            raise ValueError(f"Explicit column {explicit_column!r} missing in {csv_path}: {data_cols}")
    elif len(data_cols) == 1:
        col_name = data_cols[0]
    else:
        col_name = iface_id.strip().lower()
        if col_name not in data_cols:
            raise ValueError(f"Default column {iface_id!r} missing in {csv_path}: {data_cols}")
    col_idx = header.index(col_name)
    src_unit = meta_units.get(col_name) or fallback_unit or target_unit
    scale = _convert_series_scale(src_unit, target_unit, step_hours)
    return [
        float(cells[col_idx].strip()) * scale
        for cells in rows[1:]
        if any(cell.strip() for cell in cells)
    ]


def _extract_demand_and_instances(
    work_in: Path,
    request: Mapping[str, Any],
    doc: Mapping[str, Any],
) -> tuple[list[float], dict[str, list[float]], str, str, float]:
    devices = doc.get("devices")
    if not isinstance(devices, Mapping) or not devices:
        raise ValueError("Assembly artifact must declare non-empty 'devices'")

    grid_inst = ""
    gen_inst = ""
    load_insts: list[str] = []
    for inst_id, dev_spec in sorted(devices.items()):
        if not isinstance(dev_spec, Mapping):
            continue
        model_id = str((dev_spec.get("source_prototype") or {}).get("id") or inst_id)
        if model_id == "ies.device.grid_connection" and not grid_inst:
            grid_inst = str(inst_id)
        elif model_id == "ies.device.electric_load":
            load_insts.append(str(inst_id))
        elif model_id in {
            "ies.device.chp",
            "ies.device.gas_turbine",
            "ies.device.diesel_generator",
        } and not gen_inst:
            gen_inst = str(inst_id)

    if not grid_inst or not gen_inst or not load_insts:
        raise ValueError(
            "ies.algorithm.economic_dispatch requires grid_connection, generator, and electric_load devices"
        )

    series_map: dict[tuple[str, str], list[float]] = {}
    series_manifest = request.get("series_manifest")
    frozen = request.get("frozen_series_inputs")
    if isinstance(series_manifest, Mapping) and isinstance(series_manifest.get("devices"), list):
        for entry in series_manifest["devices"]:
            if not isinstance(entry, Mapping):
                continue
            dev = str(entry.get("device") or entry.get("instance") or "")
            iface = str(entry.get("interface") or "")
            if "values" in entry and entry["values"] is not None:
                series_map[(dev, iface)] = [float(v) for v in entry["values"]]
            elif "file" in entry and entry["file"] is not None:
                rel = _check_relative_path(entry["file"], "series_manifest.devices.file")
                series_map[(dev, iface)] = _read_single_value_csv(work_in / rel)
        time_axis = request.get("time_axis")
        point_count = int(time_axis["point_count"]) if isinstance(time_axis, Mapping) and "point_count" in time_axis else 0
        for inst_id in load_insts:
            bindings = devices[inst_id].get("predefined_interfaces") or {}
            for iface_id, binding in sorted(bindings.items()):
                if (inst_id, iface_id) not in series_map and binding.get("mode") == "constant" and point_count > 0:
                    series_map[(inst_id, iface_id)] = [float(binding["value"])] * point_count
    elif frozen is not None:
        if not isinstance(frozen, Mapping):
            raise TypeError("request.frozen_series_inputs must be a JSON object")
        baseline = doc.get("project_baseline")
        evaluation = request.get("evaluation")
        if not isinstance(baseline, Mapping) or not isinstance(evaluation, Mapping):
            raise TypeError("frozen_series_inputs requires 'project_baseline' and 'evaluation'")
        point_count = _horizon_point_count(
            str(baseline["resolution"]),
            int(baseline["start_year"]),
            int(evaluation["operation_years"]),
        )
        raw_fixed = frozen.get("fixed_resources") or {}
        object_paths = {
            str(oid): work_in / _check_relative_path(rel, "fixed_resources")
            for oid, rel in raw_fixed.items()
        }
        predicted_map = {
            (str(e.get("device") or e.get("instance") or ""), str(e.get("interface") or "")): [
                float(v) for v in e["values"]
            ]
            for e in (frozen.get("predicted_series") or ())
            if isinstance(e, Mapping) and e.get("values")
        }
        step_hours = _step_hours(request, doc)
        for inst_id in load_insts:
            dev_spec = devices[inst_id]
            bindings = dev_spec.get("predefined_interfaces") or {}
            dev_ifaces = dev_spec.get("interfaces") or {}
            model_ifaces = ((request.get("device_models") or {}).get(inst_id) or {}).get("interfaces") or {}
            for iface_id, binding in sorted(bindings.items()):
                mode = binding.get("mode")
                target_unit = str(
                    (dev_ifaces.get(iface_id) or {}).get("unit")
                    or (model_ifaces.get(iface_id) or {}).get("unit")
                    or "kW"
                )
                explicit_col = binding.get("column")
                col_arg = str(explicit_col) if explicit_col is not None else None
                if mode == "constant":
                    series_map[(inst_id, iface_id)] = [float(binding["value"])] * point_count
                elif mode == "data_repeat":
                    oid = str((binding.get("content") or binding.get("ref") or {})["object_id"])
                    cycle = _project_csv_column(
                        object_paths[oid],
                        iface_id,
                        explicit_column=col_arg,
                        target_unit=target_unit,
                        step_hours=step_hours,
                    )
                    series_map[(inst_id, iface_id)] = [cycle[i % len(cycle)] for i in range(point_count)]
                elif mode == "data_full":
                    oid = str((binding.get("content") or binding.get("ref") or {})["object_id"])
                    series_map[(inst_id, iface_id)] = _project_csv_column(
                        object_paths[oid],
                        iface_id,
                        explicit_column=col_arg,
                        target_unit=target_unit,
                        step_hours=step_hours,
                    )
                elif mode == "data_predict":
                    series_map[(inst_id, iface_id)] = predicted_map[(inst_id, iface_id)]
    else:
        raw_mat = request.get("materialized")
        if raw_mat is None and (work_in / "sequences.json").is_file():
            raw_mat = _read_json(work_in / "sequences.json")
        if not isinstance(raw_mat, Mapping) or not raw_mat.get("series"):
            raise ValueError("algorithm /work/in requires 'series_manifest', 'frozen_series_inputs', or 'materialized'")
        for entry in raw_mat["series"]:
            dev = str(entry.get("device") or entry.get("instance") or "")
            iface = str(entry.get("interface") or "")
            series_map[(dev, iface)] = [float(v) for v in entry["values"]]

    load_series = {
        inst: series_map[(inst, "electricity_demand")]
        for inst in load_insts
        if (inst, "electricity_demand") in series_map
    }
    if not load_series:
        raise ValueError("Missing electric demand series for assembly electric_load instances")

    steps = len(next(iter(load_series.values())))
    demand = [sum(vals[idx] for vals in load_series.values()) for idx in range(steps)]
    props = devices[gen_inst].get("properties") or {}
    rated_cap = float(
        (props.get("rated_electric_kw") or props.get("rated_power_kw") or {}).get("value", 600.0)
    )
    return demand, load_series, grid_inst, gen_inst, rated_cap


def solve_dispatch(work_in: Path, work_out: Path) -> None:
    """Solve convex economic dispatch via deterministic Lagrangian dual bisection."""
    request = _read_json(work_in / "request.json")
    if not isinstance(request, Mapping):
        raise TypeError("algorithm /work/in/request.json must be a JSON object")
    raw_artifact = request.get("artifact")
    if not isinstance(raw_artifact, Mapping) or not isinstance(raw_artifact.get("canonical_text"), str):
        raise TypeError("algorithm /work/in/request.json requires 'artifact.canonical_text'")
    doc = json.loads(raw_artifact["canonical_text"])
    if not isinstance(doc, Mapping):
        raise TypeError("artifact.canonical_text must decode to a JSON object")

    step_hours = _step_hours(request, doc)
    demand, load_series, grid_inst, gen_inst, default_cap = _extract_demand_and_instances(
        work_in, request, doc
    )
    steps = len(demand)

    params = _load_stage_parameters(work_in, request)
    max_iterations = int(params.get("max_iterations", 10))
    tolerance = float(params.get("tolerance", 0.001))
    gen_cost = float(params.get("generator_cost_per_kwh", 0.35))
    grid_cost = float(params.get("grid_import_cost_per_kwh", 0.85))
    gen_cap = float(params.get("generator_capacity_kw", default_cap))
    share_cap = float(params.get("local_energy_share_cap", 0.85))

    total_demand_kwh = sum(demand) * step_hours
    energy_cap_kwh = share_cap * total_demand_kwh

    def _subproblem(lam: float) -> tuple[list[float], float]:
        g_raw: list[float] = []
        dual_val = -lam * energy_cap_kwh
        for d_t in demand:
            upper = min(d_t, gen_cap)
            g_t = (
                0.0
                if grid_cost <= gen_cost + lam
                else min(upper, max(0.0, (grid_cost - gen_cost - lam) / _REG_QUAD))
            )
            g_raw.append(g_t)
            dual_val += (
                ((gen_cost + lam) * g_t + 0.5 * _REG_QUAD * (g_t * g_t) + grid_cost * (d_t - g_t))
                * step_hours
            )
        return g_raw, dual_val

    def _project(g_raw: list[float]) -> tuple[list[float], list[float], float]:
        raw_kwh = sum(g_raw) * step_hours
        scale = min(1.0, energy_cap_kwh / raw_kwh) if raw_kwh > 1e-12 else 1.0
        g_feas = [round(v * scale, 6) for v in g_raw]
        m_feas = [round(max(0.0, d_t - g_t), 6) for d_t, g_t in zip(demand, g_feas, strict=True)]
        obj = sum(
            (gen_cost * g_t + 0.5 * _REG_QUAD * (g_t * g_t) + grid_cost * m_t) * step_hours
            for g_t, m_t in zip(g_feas, m_feas, strict=True)
        )
        return g_feas, m_feas, obj

    lo, hi = 0.0, max(0.0, grid_cost - gen_cost)
    best_g, best_m = [0.0] * steps, list(demand)
    best_primal = sum(grid_cost * d_t * step_hours for d_t in demand)
    best_dual = best_primal
    final_gap = 0.0
    iters_run = 0

    g_zero, dual_zero = _subproblem(0.0)
    iter_path = work_out / "iterations.jsonl"
    with iter_path.open("w", encoding="utf-8") as iter_fh:
        if sum(g_zero) * step_hours <= energy_cap_kwh + 1e-9:
            best_g, best_m, best_primal = _project(g_zero)
            best_dual = min(dual_zero, best_primal)
            iters_run = 1
            record = {
                "iteration": 1,
                "metric": "relative_gap",
                "value": 0.0,
                "unit": "1",
                "status": "converged",
                "details": {
                    "lambda": 0.0,
                    "primal_obj": round(best_primal, 6),
                    "dual_bound": round(best_dual, 6),
                },
            }
            iter_fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
            iter_fh.flush()
        else:
            for k in range(1, max_iterations + 1):
                lam = 0.5 * (lo + hi)
                g_raw, dual_val = _subproblem(lam)
                g_feas, m_feas, primal_obj = _project(g_raw)
                if sum(g_raw) * step_hours > energy_cap_kwh:
                    lo = lam
                else:
                    hi = lam
                if primal_obj <= best_primal:
                    best_primal, best_g, best_m = primal_obj, g_feas, m_feas
                best_dual = min(max(best_dual if k > 1 else dual_val, dual_val), best_primal)
                final_gap = max(0.0, best_primal - best_dual) / max(1.0, abs(best_primal))
                iters_run = k
                status = (
                    "converged"
                    if final_gap <= tolerance
                    else ("max_iterations_reached" if k == max_iterations else "running")
                )
                record = {
                    "iteration": k,
                    "metric": "relative_gap",
                    "value": round(final_gap, 8),
                    "unit": "1",
                    "status": status,
                    "details": {
                        "lambda": round(lam, 6),
                        "primal_obj": round(best_primal, 6),
                        "dual_bound": round(best_dual, 6),
                    },
                }
                iter_fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
                iter_fh.flush()
                if status in ("converged", "max_iterations_reached"):
                    break

    peak_dispatch = max(best_g) if best_g else 0.0
    planning = doc.get("planning") or {}
    plan_vars = planning.get("variables") or {}
    raw_units = planning.get("construction_units") or {}
    unit_pvars: set[str] = set()
    units: list[dict[str, Any]] = []
    for unit_id, unit_spec in sorted(raw_units.items()):
        raw_scales = unit_spec.get("scales") or {}
        scale_keys = sorted(raw_scales) if isinstance(raw_scales, Mapping) else list(raw_scales)
        unit_pvars.update(scale_keys)
        scales = [
            {
                "planning_variable_id": pvar,
                "value": round(peak_dispatch, 6),
                "unit": str((plan_vars.get(pvar) or {}).get("unit") or "kW"),
            }
            for pvar in scale_keys
        ]
        units.append(
            {
                "unit_id": str(unit_id),
                "instance_id": str(unit_spec["device_ref"]),
                "mode": str(unit_spec["mode"]),
                "built": (str(unit_spec["mode"]) == "mandatory" or peak_dispatch > 0.0),
                "scales": scales,
            }
        )
    standalone = [
        {
            "planning_variable_id": pvar,
            "value": round(peak_dispatch, 6),
            "unit": str(spec.get("unit") or "kW"),
        }
        for pvar, spec in sorted(plan_vars.items())
        if pvar not in unit_pvars and isinstance(spec, Mapping)
    ]

    out_series = {
        f"{gen_inst}__electric_out": {
            "instance_id": gen_inst,
            "variable_id": "electric_out",
            "unit": "kW",
            "values": list(best_g),
        },
        f"{grid_inst}__electricity_import": {
            "instance_id": grid_inst,
            "variable_id": "electricity_import",
            "unit": "kW",
            "values": list(best_m),
        },
        **{
            f"{inst}__electricity_in": {
                "instance_id": inst,
                "variable_id": "electricity_in",
                "unit": "kW",
                "values": [round(v, 6) for v in vals],
            }
            for inst, vals in sorted(load_series.items())
        },
    }

    solution_payload: dict[str, Any] = {
        "schema": "ies.engineering-solution",
        "schema_version": "1.0.0",
        "solver_summary": {
            "termination_reason": "optimal" if final_gap <= tolerance else "not_solved",
            "math_status": "solved" if final_gap <= tolerance else "feasible",
            "has_feasible_solution": True,
            "objective_value": round(best_primal, 6),
            "objective_unit": "CNY",
            "best_bound": round(best_dual, 6),
            "relative_gap": round(final_gap, 8),
            "solver_diagnostics": {
                "algorithm": PLUGIN_REF,
                "iterations": iters_run,
            },
        },
        "construction_units": units,
        "series": out_series,
        "system_series": {
            "system__net_grid_import": {
                "block": "power_balance",
                "variable": "net_grid_import",
                "unit": "kW",
                "values": list(best_m),
            }
        },
        "metrics": {
            "iterations": iters_run,
            "step_hours": step_hours,
            "total_cost_cny": round(best_primal, 6),
            "total_demand_kwh": round(total_demand_kwh, 6),
            "total_dispatch_kwh": round(sum(best_g) * step_hours, 6),
            "total_grid_import_kwh": round(sum(best_m) * step_hours, 6),
        },
        "model_sources": {
            "algorithm": PLUGIN_REF,
            "step_count": steps,
        },
    }
    if standalone:
        solution_payload["planning_variables"] = standalone

    (work_out / "solution.json").write_text(
        json.dumps(solution_payload, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)
    solve_dispatch(work_in, work_out)


if __name__ == "__main__":
    main()
