"""Reference iterative economic dispatch algorithm CLI (`ies.algorithm.economic_dispatch@1.1.0`)."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

PLUGIN_REF = "ies.algorithm.economic_dispatch@1.1.0"
_REG_QUAD = 0.0005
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


def _power_to_kw_factor(
    unit: str,
    unit_conversions: Mapping[str, Any] | None,
    context: str,
) -> float:
    """Resolve multiplicative factor converting `unit` -> `kW` from `request.unit_conversions`."""
    norm = str(unit or "").strip()
    if norm == "kW":
        return 1.0
    if not norm or not isinstance(unit_conversions, Mapping):
        raise ValueError(
            f"Unsupported electricity port unit {unit!r} for {context}: "
            "requires 'kW' or power-dimension entry in request.unit_conversions"
        )
    spec = unit_conversions.get(norm)
    ref = unit_conversions.get("kW")
    ref_in_kw = 1.0
    if not isinstance(ref, Mapping):
        ref = unit_conversions.get("W")
        ref_in_kw = 0.001
    if not isinstance(spec, Mapping) or not isinstance(ref, Mapping):
        raise ValueError(
            f"Unsupported electricity port unit {unit!r} for {context}: "
            "missing unit conversion spec in request.unit_conversions"
        )
    if spec.get("is_affine") or float(spec.get("offset", 0.0)) != 0.0:
        raise ValueError(f"Unsupported affine unit {unit!r} for {context}")
    if spec.get("dims") != ref.get("dims"):
        raise ValueError(
            f"Unsupported electricity port unit {unit!r} for {context}: "
            f"dimension {spec.get('dims')!r} is not power ({ref.get('dims')!r})"
        )
    to_si = float(spec.get("to_si", 0.0))
    ref_to_si = float(ref.get("to_si", 0.0))
    if not (math.isfinite(to_si) and to_si > 0.0 and math.isfinite(ref_to_si) and ref_to_si > 0.0):
        raise ValueError(f"Invalid positive scale in request.unit_conversions for unit {unit!r}")
    return (to_si / ref_to_si) * ref_in_kw


def _scale_value_to_pvar_unit(
    peak_kw: float,
    spec: object,
    devices: Mapping[str, Any],
    unit_conversions: Mapping[str, Any] | None,
    context: str,
) -> tuple[float, str]:
    unit = ""
    if isinstance(spec, Mapping):
        raw_unit = spec.get("unit")
        if isinstance(raw_unit, str) and raw_unit.strip():
            unit = raw_unit.strip()
        else:
            dev_ref = spec.get("device_ref")
            param_id = spec.get("parameter")
            if isinstance(dev_ref, str) and isinstance(param_id, str):
                dev_spec = devices.get(dev_ref)
                if isinstance(dev_spec, Mapping):
                    props = dev_spec.get("properties")
                    if isinstance(props, Mapping) and isinstance(props.get(param_id), Mapping):
                        prop_unit = props[param_id].get("unit")
                        if isinstance(prop_unit, str) and prop_unit.strip():
                            unit = prop_unit.strip()
    if not unit:
        raise ValueError(
            f"Missing unit for {context}: declare planning.variables.<id>.unit or bound property unit"
        )
    factor = _power_to_kw_factor(unit, unit_conversions, context)
    return round(peak_kw / factor, 6), unit


def _extract_demand_and_instances(
    work_in: Path,
    request: Mapping[str, Any],
    doc: Mapping[str, Any],
) -> tuple[
    list[float],
    dict[str, tuple[str, str, float, list[float]]],
    str,
    str,
    str,
    float,
    str,
    str,
    str,
    float,
    float,
]:
    devices = doc.get("devices")
    if not isinstance(devices, Mapping) or not devices:
        raise ValueError("Assembly artifact must declare non-empty 'devices'")

    raw_unit_conversions = request.get("unit_conversions")
    unit_conversions = raw_unit_conversions if isinstance(raw_unit_conversions, Mapping) else None

    grid_inst = ""
    grid_out_port = ""
    gen_inst = ""
    gen_out_port = ""
    load_roles: list[tuple[str, str, str, float, str, float]] = []
    for inst_id, dev_spec in sorted(devices.items()):
        if not isinstance(dev_spec, Mapping):
            continue
        ifaces = dev_spec.get("interfaces")
        if not isinstance(ifaces, Mapping) or not ifaces:
            continue
        sorted_ifaces = [
            (str(pid), ps)
            for pid, ps in sorted(ifaces.items())
            if isinstance(ps, Mapping)
        ]
        predef_elec = [
            pid
            for pid, ps in sorted_ifaces
            if ps.get("type") == "predefined" and ps.get("carrier") == "electricity"
        ]
        in_elec = [
            pid
            for pid, ps in sorted_ifaces
            if ps.get("type") == "in" and ps.get("carrier") == "electricity"
        ]
        out_elec = [
            pid
            for pid, ps in sorted_ifaces
            if ps.get("type") == "out" and ps.get("carrier") == "electricity"
        ]
        has_predef = any(ps.get("type") == "predefined" for _, ps in sorted_ifaces)
        has_non_elec_in = any(
            ps.get("type") == "in" and ps.get("carrier") != "electricity"
            for _, ps in sorted_ifaces
        )
        if predef_elec and in_elec:
            predef_port = predef_elec[0]
            in_port = in_elec[0]
            predef_unit = str(ifaces[predef_port].get("unit") or "kW").strip() or "kW"
            in_unit = str(ifaces[in_port].get("unit") or "kW").strip() or "kW"
            predef_to_kw = _power_to_kw_factor(
                predef_unit, unit_conversions, f"{inst_id}.{predef_port}"
            )
            in_to_kw = _power_to_kw_factor(in_unit, unit_conversions, f"{inst_id}.{in_port}")
            load_roles.append(
                (str(inst_id), predef_port, in_port, predef_to_kw, in_unit, in_to_kw)
            )
        elif "electricity_import" in out_elec and not has_predef and not has_non_elec_in and not grid_inst:
            grid_inst = str(inst_id)
            grid_out_port = "electricity_import"
        else:
            gen_ports = [pid for pid in out_elec if pid != "electricity_import"]
            if gen_ports and not has_predef and not gen_inst:
                gen_inst = str(inst_id)
                gen_out_port = gen_ports[0]

    if not grid_inst or not gen_inst or not load_roles:
        raise ValueError(
            "ies.algorithm.economic_dispatch requires inline interfaces identifying "
            "a grid connection (out electricity_import), a dispatchable electricity generator, "
            "and at least one electric load (predefined+in electricity ports)"
        )

    grid_ifaces = devices[grid_inst].get("interfaces") or {}
    grid_unit = str((grid_ifaces.get(grid_out_port) or {}).get("unit") or "kW").strip() or "kW"
    grid_to_kw = _power_to_kw_factor(grid_unit, unit_conversions, f"{grid_inst}.{grid_out_port}")

    gen_ifaces = devices[gen_inst].get("interfaces") or {}
    gen_unit = str((gen_ifaces.get(gen_out_port) or {}).get("unit") or "kW").strip() or "kW"
    gen_to_kw = _power_to_kw_factor(gen_unit, unit_conversions, f"{gen_inst}.{gen_out_port}")

    series_map: dict[tuple[str, str], list[float]] = {}
    series_manifest = request.get("series_manifest")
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
        point_count = (
            int(time_axis["point_count"])
            if isinstance(time_axis, Mapping) and "point_count" in time_axis
            else 0
        )
        for inst_id, predef_port, _, _, _, _ in load_roles:
            bindings = devices[inst_id].get("predefined_interfaces") or {}
            if (inst_id, predef_port) not in series_map and isinstance(bindings, Mapping):
                binding = bindings.get(predef_port) or {}
                if isinstance(binding, Mapping) and binding.get("mode") == "constant" and point_count > 0:
                    series_map[(inst_id, predef_port)] = [float(binding["value"])] * point_count
    else:
        raw_mat = request.get("materialized")
        if raw_mat is None and (work_in / "sequences.json").is_file():
            raw_mat = _read_json(work_in / "sequences.json")
        if not isinstance(raw_mat, Mapping) or not raw_mat.get("series"):
            raise ValueError(
                "algorithm /work/in requires materialized series in 'series_manifest' or 'materialized' "
                "(raw 'frozen_series_inputs' CSV parsing is unsupported)"
            )
        for entry in raw_mat["series"]:
            dev = str(entry.get("device") or entry.get("instance") or "")
            iface = str(entry.get("interface") or "")
            series_map[(dev, iface)] = [float(v) for v in entry["values"]]

    load_series: dict[str, tuple[str, str, float, list[float]]] = {
        inst: (in_port, in_unit, in_to_kw, [v * predef_to_kw for v in series_map[(inst, predef_port)]])
        for inst, predef_port, in_port, predef_to_kw, in_unit, in_to_kw in load_roles
        if (inst, predef_port) in series_map
    }
    if not load_series:
        raise ValueError("Missing materialized electric demand series for assembly electric_load instances")

    steps = len(next(iter(load_series.values()))[3])
    demand = [sum(vals[idx] for _, _, _, vals in load_series.values()) for idx in range(steps)]
    props = devices[gen_inst].get("properties") or {}
    rated_prop = props.get("rated_electric_kw") or props.get("rated_power_kw")
    if isinstance(rated_prop, Mapping) and rated_prop.get("value") is not None:
        rated_unit = str(rated_prop.get("unit") or "kW").strip() or "kW"
        rated_to_kw = _power_to_kw_factor(rated_unit, unit_conversions, f"{gen_inst}.rated_capacity")
        rated_cap = float(rated_prop["value"]) * rated_to_kw
    else:
        rated_cap = 600.0
    return (
        demand,
        load_series,
        grid_inst,
        grid_out_port,
        grid_unit,
        grid_to_kw,
        gen_inst,
        gen_out_port,
        gen_unit,
        gen_to_kw,
        rated_cap,
    )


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
    raw_uc = request.get("unit_conversions")
    unit_conversions = raw_uc if isinstance(raw_uc, Mapping) else None
    (
        demand,
        load_series,
        grid_inst,
        grid_out_port,
        grid_unit,
        grid_to_kw,
        gen_inst,
        gen_out_port,
        gen_unit,
        gen_to_kw,
        default_cap,
    ) = _extract_demand_and_instances(work_in, request, doc)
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
    devices_map = doc.get("devices") if isinstance(doc.get("devices"), Mapping) else {}
    planning = doc.get("planning") or {}
    plan_vars = planning.get("variables") or {}
    raw_units = planning.get("construction_units") or {}
    unit_pvars: set[str] = set()
    units: list[dict[str, Any]] = []
    for unit_id, unit_spec in sorted(raw_units.items()):
        raw_scales = unit_spec.get("scales") or {}
        scale_keys = sorted(raw_scales) if isinstance(raw_scales, Mapping) else list(raw_scales)
        unit_pvars.update(scale_keys)
        scales = []
        for pvar in scale_keys:
            scaled_val, pvar_unit = _scale_value_to_pvar_unit(
                peak_dispatch,
                plan_vars.get(pvar),
                devices_map,
                unit_conversions,
                f"planning.variables.{pvar}",
            )
            scales.append({"planning_variable_id": pvar, "value": scaled_val, "unit": pvar_unit})
        units.append(
            {
                "unit_id": str(unit_id),
                "instance_id": str(unit_spec["device_ref"]),
                "mode": str(unit_spec["mode"]),
                "built": (str(unit_spec["mode"]) == "mandatory" or peak_dispatch > 0.0),
                "scales": scales,
            }
        )
    standalone = []
    for pvar, spec in sorted(plan_vars.items()):
        if pvar not in unit_pvars and isinstance(spec, Mapping):
            scaled_val, pvar_unit = _scale_value_to_pvar_unit(
                peak_dispatch,
                spec,
                devices_map,
                unit_conversions,
                f"planning.variables.{pvar}",
            )
            standalone.append({"planning_variable_id": pvar, "value": scaled_val, "unit": pvar_unit})

    out_series = {
        f"{gen_inst}__{gen_out_port}": {
            "instance_id": gen_inst,
            "variable_id": gen_out_port,
            "unit": gen_unit,
            "values": [round(v / gen_to_kw, 6) for v in best_g],
        },
        f"{grid_inst}__{grid_out_port}": {
            "instance_id": grid_inst,
            "variable_id": grid_out_port,
            "unit": grid_unit,
            "values": [round(v / grid_to_kw, 6) for v in best_m],
        },
        **{
            f"{inst}__{in_port}": {
                "instance_id": inst,
                "variable_id": in_port,
                "unit": in_unit,
                "values": [round(v / in_to_kw, 6) for v in vals_kw],
            }
            for inst, (in_port, in_unit, in_to_kw, vals_kw) in sorted(load_series.items())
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
