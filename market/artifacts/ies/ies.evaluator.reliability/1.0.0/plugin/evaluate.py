"""Outage backup & supply reliability evaluator CLI (`ies.evaluator.reliability@1.0.0`).

Scans all candidate outage start steps using true pre-outage storage state of charge
from the baseline economic dispatch solution (never injecting outage timestamps into
optimization, avoiding perfect-foresight pre-charging).
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

PLUGIN_REF = "ies.evaluator.reliability@1.0.0"

_EPS = 1e-12
_CMP_TOL = 1e-9

_CAPACITY_PROP_CANDIDATES = (
    "capacity_kwh",
    "rated_capacity_kwh",
    "energy_capacity_kwh",
    "capacity",
)
_DISCHARGE_POWER_PROP_CANDIDATES = (
    "max_discharge_kw",
    "rated_power_kw",
    "discharge_power_kw",
    "rated_discharge_power_kw",
    "max_power_kw",
)


@dataclass(frozen=True, slots=True)
class StorageUnit:
    """Resolved effective outage-backup parameters for a single storage instance."""

    instance_id: str
    built: bool
    capacity_kwh: float
    rated_power_kw: float
    discharge_efficiency: float
    initial_soc: float
    device_min_soc: float
    effective_min_soc: float
    min_soc_overridden: bool
    stored_energy_kwh: list[float]
    capacity_retention: list[float]
    retention_source: str

    @property
    def min_energy_kwh(self) -> float:
        return self.effective_min_soc * self.capacity_kwh * self.capacity_retention[0]

    def min_energy_at(self, step: int) -> float:
        return self.effective_min_soc * self.capacity_kwh * self.capacity_retention[step]

    @property
    def initial_energy_kwh(self) -> float:
        return self.initial_soc * self.capacity_kwh


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_request_and_parameters(work_in: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    req: dict[str, Any] = {}
    params: dict[str, Any] = {}
    req_path = work_in / "request.json"
    if req_path.is_file():
        raw_req = _read_json(req_path)
        if isinstance(raw_req, Mapping):
            req = dict(raw_req)
            if isinstance(raw_req.get("parameters"), Mapping):
                params.update(raw_req["parameters"])
    params_path = work_in / "parameters.json"
    if params_path.is_file():
        raw_params = _read_json(params_path)
        if isinstance(raw_params, Mapping):
            if set(raw_params.keys()) == {"parameters"} and isinstance(
                raw_params["parameters"], Mapping
            ):
                params.update(raw_params["parameters"])
            else:
                params.update(raw_params)
    return req, params


def _load_artifact_doc(request: Mapping[str, Any]) -> dict[str, Any]:
    artifact = request.get("artifact")
    if not isinstance(artifact, Mapping):
        return {}
    canonical_text = artifact.get("canonical_text")
    if isinstance(canonical_text, str) and canonical_text.strip():
        parsed = json.loads(canonical_text)
        if isinstance(parsed, Mapping):
            return dict(parsed)
    if isinstance(artifact.get("devices"), Mapping):
        return dict(artifact)
    return {}


def _str_set(raw: Any, default: tuple[str, ...]) -> set[str]:
    if raw is None:
        return set(default)
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        raise ValueError(f"Selector parameter must be a list of non-empty strings: {raw!r}")
    return set(raw)


def _device_ref_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"Device reference list must be a list: {raw!r}")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if isinstance(item, Mapping) and isinstance(item.get("instance_id"), str) and item["instance_id"]:
            inst = item["instance_id"]
            if inst not in seen:
                seen.add(inst)
                out.append(inst)
        else:
            raise ValueError(f"Invalid device reference entry: {item!r}")
    return out


def _float_param(raw: Any, *, name: str, default: float) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"Parameter {name!r} must be a finite number: {raw!r}")
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"Parameter {name!r} must be finite: {raw!r}")
    return val


def _optional_float_param(raw: Any, *, name: str) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"Parameter {name!r} must be a finite number or null: {raw!r}")
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"Parameter {name!r} must be finite: {raw!r}")
    return val


def _power_to_kw_scale(unit: str, unit_conversions: Mapping[str, Any]) -> float | None:
    spec = unit_conversions.get(unit)
    if isinstance(spec, Mapping) and spec.get("dims") == {"power": 1} and "to_si" in spec:
        kw_spec = unit_conversions.get("kW")
        kw_to_si = (
            float(kw_spec["to_si"])
            if isinstance(kw_spec, Mapping) and "to_si" in kw_spec
            else 1000.0
        )
        return float(spec["to_si"]) / kw_to_si
    if unit == "kW":
        return 1.0
    return None


def _energy_to_kwh_scale(unit: str, unit_conversions: Mapping[str, Any]) -> float | None:
    spec = unit_conversions.get(unit)
    if isinstance(spec, Mapping) and spec.get("dims") == {"energy": 1} and "to_si" in spec:
        kwh_spec = unit_conversions.get("kWh")
        kwh_to_si = (
            float(kwh_spec["to_si"])
            if isinstance(kwh_spec, Mapping) and "to_si" in kwh_spec
            else 3.6e6
        )
        return float(spec["to_si"]) / kwh_to_si
    if unit == "kWh":
        return 1.0
    return None


def _dimensionless_scale(unit: str, unit_conversions: Mapping[str, Any]) -> float:
    spec = unit_conversions.get(unit)
    if isinstance(spec, Mapping) and "to_si" in spec:
        dims = spec.get("dims")
        if dims is None or dims == {}:
            return float(spec["to_si"])
    if unit in ("", "1", "-"):
        return 1.0
    raise ValueError(f"Missing or unsupported dimensionless unit_conversions entry for {unit!r}")


def _convert_value(
    value: float,
    unit: str,
    target: str,
    unit_conversions: Mapping[str, Any],
) -> float:
    if target == "kWh":
        scale = _energy_to_kwh_scale(unit, unit_conversions)
        if scale is None:
            raise ValueError(f"Cannot convert unit {unit!r} to kWh")
        return value * scale
    if target == "kW":
        scale = _power_to_kw_scale(unit, unit_conversions)
        if scale is None:
            raise ValueError(f"Cannot convert unit {unit!r} to kW")
        return value * scale
    if target == "1":
        return value * _dimensionless_scale(unit, unit_conversions)
    raise ValueError(f"Unknown conversion target: {target!r}")


def _is_electric_carrier(carrier: Any) -> bool:
    c = str(carrier or "").lower()
    return c == "electricity" or c.startswith("electricity_") or c.startswith("electric")


def _has_electric_port(device_def: Mapping[str, Any]) -> bool:
    interfaces = device_def.get("interfaces")
    if not isinstance(interfaces, Mapping):
        return False
    for iface in interfaces.values():
        if not isinstance(iface, Mapping):
            continue
        itype = str(iface.get("type") or "")
        if itype not in ("in", "out", "bidirectional"):
            continue
        if _is_electric_carrier(iface.get("carrier")):
            return True
    return False


def _has_open_electric_discharge_port(
    inst: str,
    device_def: Mapping[str, Any],
    closed_ports: set[str],
) -> bool:
    """Return True if the device declares at least one non-closed electric out/bidirectional port."""
    interfaces = device_def.get("interfaces")
    if not isinstance(interfaces, Mapping):
        return False
    for iface_id, iface in interfaces.items():
        if not isinstance(iface, Mapping):
            continue
        itype = str(iface.get("type") or "")
        if itype not in ("out", "bidirectional"):
            continue
        if not _is_electric_carrier(iface.get("carrier")):
            continue
        if f"{inst}.{iface_id}" in closed_ports:
            continue
        return True
    return False


def _autodetect_electric_devices(devices_doc: Mapping[str, Any], category: str) -> list[str]:
    found: list[str] = []
    for inst in sorted(devices_doc):
        dev = devices_doc[inst]
        if isinstance(dev, Mapping) and dev.get("category") == category and _has_electric_port(dev):
            found.append(str(inst))
    return found


def _autodetect_backup_storage_devices(
    devices_doc: Mapping[str, Any],
    closed_ports: set[str],
) -> list[str]:
    """Auto-detect electric storage devices with an open electric discharge (out/bidirectional) port."""
    found: list[str] = []
    for inst in sorted(devices_doc):
        dev = devices_doc[inst]
        if (
            isinstance(dev, Mapping)
            and dev.get("category") == "storage"
            and _has_open_electric_discharge_port(str(inst), dev, closed_ports)
        ):
            found.append(str(inst))
    return found


def _extract_solution_scalings(
    solution: Mapping[str, Any],
) -> tuple[dict[str, tuple[float, str]], dict[str, bool], dict[str, list[tuple[float, str]]]]:
    """Extract solved planning variables, built flags, and per-instance scales from solution.json."""
    solved_pvars: dict[str, tuple[float, str]] = {}
    built_by_instance: dict[str, bool] = {}
    scales_by_instance: dict[str, list[tuple[float, str]]] = {}

    raw_pvars = solution.get("planning_variables")
    if isinstance(raw_pvars, list):
        for entry in raw_pvars:
            if not isinstance(entry, Mapping):
                continue
            pid = entry.get("planning_variable_id")
            val = entry.get("value")
            unit = entry.get("unit")
            if isinstance(pid, str) and pid and isinstance(val, (int, float)) and not isinstance(val, bool):
                solved_pvars[pid] = (float(val), str(unit or "1"))

    raw_units = solution.get("construction_units")
    if isinstance(raw_units, list):
        for unit_entry in raw_units:
            if not isinstance(unit_entry, Mapping):
                continue
            inst = unit_entry.get("instance_id")
            built = unit_entry.get("built")
            if isinstance(inst, str) and inst and isinstance(built, bool):
                if inst not in built_by_instance:
                    built_by_instance[inst] = built
                else:
                    built_by_instance[inst] = built_by_instance[inst] or built
            raw_scales = unit_entry.get("scales")
            if isinstance(raw_scales, list):
                for scale in raw_scales:
                    if not isinstance(scale, Mapping):
                        continue
                    pid = scale.get("planning_variable_id")
                    val = scale.get("value")
                    sunit = scale.get("unit")
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        pair = (float(val), str(sunit or "1"))
                        if isinstance(pid, str) and pid:
                            solved_pvars[pid] = pair
                        if isinstance(inst, str) and inst:
                            scales_by_instance.setdefault(inst, []).append(pair)

    return solved_pvars, built_by_instance, scales_by_instance


def _map_planning_variables(planning_doc: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    """Map (device_ref, parameter) -> planning_variable_id from artifact canonical_text."""
    mapping: dict[tuple[str, str], str] = {}
    variables = planning_doc.get("variables")
    if not isinstance(variables, Mapping):
        return mapping
    for pvar_id, spec in variables.items():
        if not isinstance(spec, Mapping):
            continue
        dev_ref = spec.get("device_ref")
        param = spec.get("parameter")
        if isinstance(dev_ref, str) and dev_ref and isinstance(param, str) and param:
            mapping[(dev_ref, param)] = str(pvar_id)
    return mapping


def _resolve_property(
    *,
    inst: str,
    prop_names: Sequence[str],
    target_unit: str,
    devices_doc: Mapping[str, Any],
    pvar_map: Mapping[tuple[str, str], str],
    solved_pvars: Mapping[str, tuple[float, str]],
    scales_by_instance: Mapping[str, list[tuple[float, str]]],
    unit_conversions: Mapping[str, Any],
) -> float | None:
    dev = devices_doc.get(inst)
    raw_props = dev.get("properties") if isinstance(dev, Mapping) else None
    props = raw_props if isinstance(raw_props, Mapping) else {}

    # 1. Check solved planning variables mapped to (inst, prop_name)
    for prop_name in prop_names:
        pvar_id = pvar_map.get((inst, prop_name))
        if pvar_id is not None and pvar_id in solved_pvars:
            val, unit = solved_pvars[pvar_id]
            return _convert_value(val, unit, target_unit, unit_conversions)

    # 2. Check static device property values in artifact.canonical_text
    has_null_matching_prop = False
    for prop_name in prop_names:
        if prop_name not in props:
            continue
        prop_spec = props[prop_name]
        if isinstance(prop_spec, Mapping):
            raw_val = prop_spec.get("value")
            unit = str(prop_spec.get("unit") or target_unit)
        else:
            raw_val = prop_spec
            unit = target_unit
        if raw_val is None:
            has_null_matching_prop = True
            continue
        if isinstance(raw_val, bool):
            raise ValueError(f"Property {inst}.{prop_name} must be numeric, got boolean")
        val = float(raw_val)
        return _convert_value(val, unit, target_unit, unit_conversions)

    # 3. Fallback: if a sizing property is declared with null value (or artifact omitted planning.variables)
    #    and construction_units.scales carries exactly one scale of the target dimension, use it.
    if target_unit in ("kWh", "kW") and (has_null_matching_prop or not pvar_map):
        matching_scales: list[float] = []
        for sval, sunit in scales_by_instance.get(inst, ()):
            scale = (
                _energy_to_kwh_scale(sunit, unit_conversions)
                if target_unit == "kWh"
                else _power_to_kw_scale(sunit, unit_conversions)
            )
            if scale is not None:
                matching_scales.append(sval * scale)
        if len(matching_scales) == 1:
            return matching_scales[0]

    return None


def _read_numeric_csv(path: Path) -> list[float]:
    vals: list[float] = []
    with path.open("r", encoding="utf-8") as fh:
        header = fh.readline().strip()
        if header.lower() not in ("value", ""):
            try:
                vals.append(float(header))
            except ValueError:
                pass
        for line in fh:
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            vals.append(float(raw.split(",")[0]))
    return vals


def _load_capacity_retention(
    *,
    inst: str,
    step_count: int,
    work_in: Path,
    request: Mapping[str, Any],
    devices_doc: Mapping[str, Any],
    series_by_inst_var: Mapping[tuple[str, str], Mapping[str, Any]],
) -> tuple[list[float], str]:
    """Resolve stepwise capacity_retention[t] aligned with battery@r5 (default 1.0)."""
    # 1. series_manifest.devices (standard stage input for predefined_interfaces)
    series_manifest = request.get("series_manifest")
    if isinstance(series_manifest, Mapping):
        for entry in series_manifest.get("devices") or ():
            if not isinstance(entry, Mapping):
                continue
            if entry.get("device") != inst or entry.get("interface") != "capacity_retention":
                continue
            if "values" in entry and entry["values"] is not None:
                raw_vals = entry["values"]
                source = "series_manifest (inline)"
            elif isinstance(entry.get("file"), str) and entry["file"]:
                rel = entry["file"]
                raw_vals = _read_numeric_csv(work_in / rel)
                source = f"series_manifest ({rel})"
            else:
                continue
            vals = _validate_retention_series(raw_vals, inst=inst, step_count=step_count)
            return vals, source

    # 2. Fallback: solution.series entry with variable_id == "capacity_retention"
    sol_entry = series_by_inst_var.get((inst, "capacity_retention"))
    if isinstance(sol_entry, Mapping) and sol_entry.get("values") is not None:
        vals = _validate_retention_series(
            sol_entry["values"], inst=inst, step_count=step_count
        )
        return vals, "solution.series"

    # 3. Static constant in artifact.canonical_text predefined_interfaces
    dev = devices_doc.get(inst)
    predef = dev.get("predefined_interfaces") if isinstance(dev, Mapping) else None
    ret_spec = predef.get("capacity_retention") if isinstance(predef, Mapping) else None
    if isinstance(ret_spec, Mapping) and ret_spec.get("mode") == "constant":
        raw_c = ret_spec.get("value")
        if isinstance(raw_c, (int, float)) and not isinstance(raw_c, bool):
            c_val = float(raw_c)
            if not math.isfinite(c_val) or c_val < 0.0 or c_val > 1.0 + _CMP_TOL:
                raise ValueError(
                    f"Storage {inst} capacity_retention constant out of [0, 1]: {c_val}"
                )
            return [min(1.0, max(0.0, c_val))] * step_count, "predefined_interfaces (constant)"

    # 4. Default (e.g. battery@r4 without capacity_retention)
    return [1.0] * step_count, "default (1.0)"


def _validate_retention_series(
    raw_vals: Sequence[Any], *, inst: str, step_count: int
) -> list[float]:
    if len(raw_vals) != step_count:
        raise ValueError(
            f"Storage {inst} capacity_retention length {len(raw_vals)} != {step_count}"
        )
    out: list[float] = []
    for idx, item in enumerate(raw_vals):
        v = float(item)
        if not math.isfinite(v) or v < 0.0 or v > 1.0 + _CMP_TOL:
            raise ValueError(
                f"Storage {inst} capacity_retention[{idx}] out of [0, 1]: {v}"
            )
        out.append(min(1.0, max(0.0, v)))
    return out


def _step_to_timestamp_str(
    start_year: int | None, step_hours: float, step_idx: int
) -> str:
    if start_year is None:
        return "-"
    dt = datetime(start_year, 1, 1, 0, 0) + timedelta(
        seconds=round(step_idx * step_hours * 3600.0)
    )
    return dt.strftime("%Y-%m-%d %H:%M")


def _reason_label(code: str) -> dict[str, str]:
    labels: dict[str, dict[str, str]] = {
        "none": {"zh-CN": "无缺口", "en-US": "None"},
        "island_no_backup": {
            "zh-CN": "孤岛无可用保供电源/零容量",
            "en-US": "Islanded no available backup / zero capacity",
        },
        "pcs_power_limit": {
            "zh-CN": "PCS 功率受限",
            "en-US": "PCS power limit",
        },
        "energy_exhaustion": {
            "zh-CN": "可用能量耗尽",
            "en-US": "Energy exhaustion",
        },
        "power_then_energy": {
            "zh-CN": "先功率后能量共同受限",
            "en-US": "Power-then-energy combined limit",
        },
        "energy_then_power": {
            "zh-CN": "先能量后功率共同受限",
            "en-US": "Energy-then-power combined limit",
        },
    }
    return labels.get(code, labels["none"])


def _resolve_storage_units(
    *,
    storage_instances: Sequence[str],
    devices_doc: Mapping[str, Any],
    pvar_map: Mapping[tuple[str, str], str],
    solved_pvars: Mapping[str, tuple[float, str]],
    built_by_instance: Mapping[str, bool],
    scales_by_instance: Mapping[str, list[tuple[float, str]]],
    series_by_inst_var: Mapping[tuple[str, str], Mapping[str, Any]],
    emergency_min_soc: float | None,
    storage_energy_var_ids: set[str],
    unit_conversions: Mapping[str, Any],
    step_count: int,
    feasible: bool,
    work_in: Path,
    request: Mapping[str, Any],
) -> list[StorageUnit]:
    units: list[StorageUnit] = []
    for inst in storage_instances:
        built = built_by_instance.get(inst, True)
        device_min_soc = _resolve_property(
            inst=inst,
            prop_names=("min_soc",),
            target_unit="1",
            devices_doc=devices_doc,
            pvar_map=pvar_map,
            solved_pvars=solved_pvars,
            scales_by_instance=scales_by_instance,
            unit_conversions=unit_conversions,
        )
        if device_min_soc is None:
            device_min_soc = 0.0
        if device_min_soc < -_EPS or device_min_soc > 1.0 + _EPS:
            raise ValueError(f"Storage {inst} min_soc out of [0, 1]: {device_min_soc}")
        device_min_soc = min(1.0, max(0.0, device_min_soc))

        eff_min_soc = emergency_min_soc if emergency_min_soc is not None else device_min_soc

        eta_d = _resolve_property(
            inst=inst,
            prop_names=("discharge_efficiency",),
            target_unit="1",
            devices_doc=devices_doc,
            pvar_map=pvar_map,
            solved_pvars=solved_pvars,
            scales_by_instance=scales_by_instance,
            unit_conversions=unit_conversions,
        )
        if eta_d is None:
            eta_d = 1.0
        if eta_d <= 0.0 or eta_d > 1.0 + _CMP_TOL:
            raise ValueError(f"Storage {inst} discharge_efficiency out of (0, 1]: {eta_d}")
        eta_d = min(1.0, eta_d)

        initial_soc = _resolve_property(
            inst=inst,
            prop_names=("initial_soc",),
            target_unit="1",
            devices_doc=devices_doc,
            pvar_map=pvar_map,
            solved_pvars=solved_pvars,
            scales_by_instance=scales_by_instance,
            unit_conversions=unit_conversions,
        )
        if initial_soc is None:
            initial_soc = 0.0
        if initial_soc < -_EPS or initial_soc > 1.0 + _EPS:
            raise ValueError(f"Storage {inst} initial_soc out of [0, 1]: {initial_soc}")
        initial_soc = min(1.0, max(0.0, initial_soc))

        if not built:
            capacity_kwh = 0.0
            rated_power_kw = 0.0
            stored_energy_kwh = [0.0] * step_count
        else:
            resolved_cap = _resolve_property(
                inst=inst,
                prop_names=_CAPACITY_PROP_CANDIDATES,
                target_unit="kWh",
                devices_doc=devices_doc,
                pvar_map=pvar_map,
                solved_pvars=solved_pvars,
                scales_by_instance=scales_by_instance,
                unit_conversions=unit_conversions,
            )
            capacity_kwh = max(0.0, resolved_cap) if resolved_cap is not None else 0.0

            if capacity_kwh <= _EPS:
                rated_power_kw = 0.0
            else:
                resolved_power = _resolve_property(
                    inst=inst,
                    prop_names=_DISCHARGE_POWER_PROP_CANDIDATES,
                    target_unit="kW",
                    devices_doc=devices_doc,
                    pvar_map=pvar_map,
                    solved_pvars=solved_pvars,
                    scales_by_instance=scales_by_instance,
                    unit_conversions=unit_conversions,
                )
                if resolved_power is None:
                    if feasible:
                        raise ValueError(
                            f"Backup storage {inst!r} is built with positive capacity "
                            f"({capacity_kwh} kWh) but no discharge power property matched "
                            f"{list(_DISCHARGE_POWER_PROP_CANDIDATES)!r}"
                        )
                    rated_power_kw = 0.0
                else:
                    rated_power_kw = max(0.0, resolved_power)

            stored_energy_kwh = [0.0] * step_count
            if feasible and capacity_kwh > _EPS:
                matched_entry: Mapping[str, Any] | None = None
                for var_id in sorted(storage_energy_var_ids):
                    candidate = series_by_inst_var.get((inst, var_id))
                    if candidate is not None:
                        matched_entry = candidate
                        break
                if matched_entry is None:
                    raise ValueError(
                        f"Backup storage {inst!r} is built with positive capacity "
                        f"({capacity_kwh} kWh) but no state series matched "
                        f"storage_energy_variable_ids={sorted(storage_energy_var_ids)!r}"
                    )
                raw_vals = matched_entry.get("values") or ()
                if len(raw_vals) != step_count:
                    raise ValueError(
                        f"Storage {inst} energy series length {len(raw_vals)} != {step_count}"
                    )
                unit = str(matched_entry.get("unit") or "kWh")
                scale = _energy_to_kwh_scale(unit, unit_conversions)
                if scale is None:
                    raise ValueError(
                        f"Storage {inst} energy series has non-energy unit {unit!r}"
                    )
                stored_energy_kwh = [max(0.0, float(v) * scale) for v in raw_vals]

        capacity_retention, retention_source = _load_capacity_retention(
            inst=inst,
            step_count=step_count,
            work_in=work_in,
            request=request,
            devices_doc=devices_doc,
            series_by_inst_var=series_by_inst_var,
        )

        units.append(
            StorageUnit(
                instance_id=inst,
                built=built,
                capacity_kwh=capacity_kwh,
                rated_power_kw=rated_power_kw,
                discharge_efficiency=eta_d,
                initial_soc=initial_soc,
                device_min_soc=device_min_soc,
                effective_min_soc=eff_min_soc,
                min_soc_overridden=emergency_min_soc is not None,
                stored_energy_kwh=stored_energy_kwh,
                capacity_retention=capacity_retention,
                retention_source=retention_source,
            )
        )
    return units


def _accumulate_power_series(
    target: list[float],
    values: Sequence[Any],
    scale: float,
    *,
    label: str,
) -> None:
    if len(values) != len(target):
        raise ValueError(f"Series {label} length {len(values)} != expected {len(target)}")
    for idx, val in enumerate(values):
        v = float(val) * scale
        if v > 0.0:
            target[idx] += v


def _multi_storage_step(
    e_cell: list[float],
    min_e_t: list[float],
    eta_d: list[float],
    p_max: list[float],
    p_req: float,
    dt: float,
    still_continuous: bool,
) -> tuple[float, float, bool, bool, bool]:
    """Advance multi-storage continuous-time depletion for one step of duration ``dt``.

    Tracks physical cell energy ``e_cell`` against stepwise floor ``min_e_t`` so
    cross-year ``capacity_retention[t]`` switching inside an outage window is exact.

    Returns ``(continuous_hours_delta, eue_kwh_delta, next_still_continuous,
    power_limited, energy_limited)``. Mutates ``e_cell`` in place.
    """
    if p_req <= _EPS:
        return (dt if still_continuous else 0.0), 0.0, still_continuous, False, False

    n = len(e_cell)
    e_ac = [
        (e_cell[i] - min_e_t[i]) * eta_d[i] if e_cell[i] > min_e_t[i] else 0.0
        for i in range(n)
    ]
    caps = [0.0] * n
    total_cap = 0.0
    total_p_cap = 0.0
    has_energy_above_p_cap = False
    for i in range(n):
        ei = e_ac[i]
        pi = p_max[i]
        if ei <= _EPS or pi <= _EPS:
            continue
        p_cap_i = pi * dt
        total_p_cap += p_cap_i
        if ei > p_cap_i + _EPS:
            has_energy_above_p_cap = True
        ci = min(ei, p_cap_i)
        caps[i] = ci
        total_cap += ci

    req_kwh = p_req * dt
    if total_cap >= req_kwh - _EPS:
        # Full step can be served. Water-fill active batteries to equalize
        # remaining runtime e_ac[i] / p_max[i].
        active_indices = [i for i in range(n) if caps[i] > _EPS]
        if req_kwh >= total_cap - _EPS:
            for i in active_indices:
                e_cell[i] = max(min_e_t[i], e_cell[i] - caps[i] / eta_d[i])
        elif active_indices:
            lo = 0.0
            hi = max(e_ac[i] / p_max[i] for i in active_indices)
            for _ in range(56):
                mid = 0.5 * (lo + hi)
                drawn = 0.0
                for i in active_indices:
                    u = e_ac[i] - mid * p_max[i]
                    if u > 0.0:
                        drawn += caps[i] if u > caps[i] else u
                if drawn > req_kwh:
                    lo = mid
                else:
                    hi = mid
            level = 0.5 * (lo + hi)
            for i in active_indices:
                u = e_ac[i] - level * p_max[i]
                if u > 0.0:
                    draw_i = caps[i] if u > caps[i] else u
                    e_cell[i] = max(min_e_t[i], e_cell[i] - draw_i / eta_d[i])

        return (dt if still_continuous else 0.0), 0.0, still_continuous, False, False

    # Cannot sustain full p_req across the whole step.
    power_limited = total_p_cap < req_kwh - _EPS and has_energy_above_p_cap
    energy_limited = any(
        e_ac[i] <= p_max[i] * dt + _EPS
        for i in range(n)
        if p_max[i] > _EPS
    )
    if not power_limited and not energy_limited:
        energy_limited = True

    cont_delta = 0.0
    if still_continuous:
        e_dep = 0.0
        p_act = 0.0
        breakpoints: list[tuple[float, float, float]] = []
        for i in range(n):
            ei = e_ac[i]
            pi = p_max[i]
            if ei <= _EPS or pi <= _EPS:
                continue
            p_act += pi
            breakpoints.append((ei / pi, ei, pi))
        if p_act < p_req - _EPS:
            tau = 0.0
        else:
            breakpoints.sort(key=lambda item: item[0])
            tau = -1.0
            for r_i, ei, pi in breakpoints:
                if e_dep + p_act * r_i < p_req * r_i - _EPS:
                    denom = p_req - p_act
                    tau = e_dep / denom if denom > _EPS else 0.0
                    break
                e_dep += ei
                p_act -= pi
            if tau < 0.0:
                tau = e_dep / p_req if p_req > _EPS else 0.0
            tau = max(0.0, min(dt, tau))
        cont_delta = tau

    for i in range(n):
        if caps[i] > _EPS:
            e_cell[i] = max(min_e_t[i], e_cell[i] - caps[i] / eta_d[i])
    eue_delta = max(0.0, req_kwh - total_cap)
    return cont_delta, eue_delta, False, power_limited, energy_limited


def _classify_window_reasons(
    *,
    compliant: bool,
    has_active_storage: bool,
    first_step_reason: str | None,
    saw_power_limit: bool,
    saw_energy_exhaust: bool,
) -> tuple[str, str]:
    """Return (first_deficit_reason_code, window_bottleneck_reasons_code)."""
    if compliant:
        return "none", "none"
    if not has_active_storage:
        return "island_no_backup", "island_no_backup"
    first = first_step_reason or (
        "pcs_power_limit" if saw_power_limit else "energy_exhaustion"
    )
    if saw_power_limit and saw_energy_exhaust:
        if first == "pcs_power_limit":
            return first, "power_then_energy"
        if first == "energy_exhaustion":
            return first, "energy_then_power"
        return first, "power_then_energy"
    if saw_power_limit:
        return first, "pcs_power_limit"
    return first, "energy_exhaustion"


def _is_worse_window(
    cont_a: float,
    eue_a: float,
    step_a: int,
    cont_b: float,
    eue_b: float,
    step_b: int,
) -> bool:
    """Return True if window A is strictly worse than window B."""
    if cont_a < cont_b - _CMP_TOL:
        return True
    if cont_a > cont_b + _CMP_TOL:
        return False
    if eue_a > eue_b + _CMP_TOL:
        return True
    if eue_a < eue_b - _CMP_TOL:
        return False
    return step_a < step_b


def _scan_outage_windows(
    *,
    net_req_kw: list[float],
    storages: Sequence[StorageUnit],
    step_hours: float,
    effective_h: float,
) -> tuple[
    list[float],
    list[float],
    list[float],
    list[str],
    list[str],
    int,
    float,
    float,
    int,
    list[tuple[int, float, float, float, float, bool, str, str]],
]:
    """Scan all valid candidate outage start steps.

    Returns:
        cont_by_start: continuous backup hours per candidate start step
        pre_ac_by_start: total pre-outage usable AC energy (kWh) per candidate start step
        eue_by_start: window EUE (kWh) per candidate start step
        first_reason_by_start: first deficit reason code per candidate start step
        bottleneck_by_start: full-window bottleneck reason code per candidate start step
        worst_step: worst outage start step index
        worst_cont_h: worst continuous backup hours
        worst_eue_kwh: worst window EUE (kWh)
        compliant_count: number of compliant candidate windows
        top_worst: up to 10 worst window tuples
            (start_step, cont_h, eue_kwh, pre_ac_kwh, net_demand_kwh, compliant,
             first_reason, bottleneck_reason)
    """
    step_count = len(net_req_kw)
    n_steps = max(1, math.ceil((effective_h - _EPS) / step_hours))
    if n_steps > step_count:
        n_steps = step_count
    delta_last = effective_h - (n_steps - 1) * step_hours
    if delta_last <= _EPS:
        delta_last = step_hours
    num_windows = step_count - n_steps + 1

    # Prefix sums of net_req_kw * step_hours for O(1) depleted-tail EUE & net window demand.
    prefix_req_kwh = [0.0] * (step_count + 1)
    running = 0.0
    for idx, p in enumerate(net_req_kw):
        running += p * step_hours
        prefix_req_kwh[idx + 1] = running

    active_storages = [
        s for s in storages if s.built and s.capacity_kwh > _EPS and s.rated_power_kw > _EPS
    ]
    num_active = len(active_storages)

    cont_by_start = [0.0] * num_windows
    pre_ac_by_start = [0.0] * num_windows
    eue_by_start = [0.0] * num_windows
    first_reason_by_start = ["none"] * num_windows
    bottleneck_by_start = ["none"] * num_windows

    worst_step = 0
    worst_cont = math.inf
    worst_eue = -1.0
    compliant_count = 0

    last_offset = n_steps - 1
    compliance_h_threshold = effective_h - _CMP_TOL

    if num_active == 0:
        for k in range(num_windows):
            end_full = k + last_offset
            eue = (prefix_req_kwh[end_full] - prefix_req_kwh[k]) + net_req_kw[end_full] * delta_last
            cont = 0.0
            for j in range(n_steps):
                if net_req_kw[k + j] > _EPS:
                    break
                cont += delta_last if j == last_offset else step_hours
            cont_by_start[k] = cont
            eue_by_start[k] = eue
            comp = cont >= compliance_h_threshold and eue <= _CMP_TOL
            fr, br = _classify_window_reasons(
                compliant=comp,
                has_active_storage=False,
                first_step_reason=None,
                saw_power_limit=False,
                saw_energy_exhaust=False,
            )
            first_reason_by_start[k] = fr
            bottleneck_by_start[k] = br
            if comp:
                compliant_count += 1
            if _is_worse_window(cont, eue, k, worst_cont, worst_eue, worst_step):
                worst_step = k
                worst_cont = cont
                worst_eue = eue
    elif num_active == 1:
        s0 = active_storages[0]
        p_max0 = s0.rated_power_kw
        eta0 = s0.discharge_efficiency
        cap0 = s0.capacity_kwh
        eff_min0 = s0.effective_min_soc
        ret0 = s0.capacity_retention
        init_e0 = s0.initial_energy_kwh
        se0 = s0.stored_energy_kwh
        min_e_arr0 = [eff_min0 * cap0 * r for r in ret0]
        retention_constant0 = len(set(ret0)) <= 1

        for k in range(num_windows):
            e_cell = init_e0 if k == 0 else se0[k - 1]
            min_e_start = min_e_arr0[k]
            avail_cell_start = e_cell - min_e_start
            pre_ac_by_start[k] = avail_cell_start * eta0 if avail_cell_start > 0.0 else 0.0

            cont = 0.0
            eue = 0.0
            still_cont = True
            first_step_reason: str | None = None
            saw_power = False
            saw_energy = False

            for j in range(n_steps):
                t = k + j
                dt = delta_last if j == last_offset else step_hours
                p_req = net_req_kw[t]
                if p_req <= _EPS:
                    if still_cont:
                        cont += dt
                    continue
                min_e_t = min_e_arr0[t]
                avail_cell = e_cell - min_e_t
                e_ac = avail_cell * eta0 if avail_cell > 0.0 else 0.0
                if e_ac <= _EPS:
                    still_cont = False
                    saw_energy = True
                    if first_step_reason is None:
                        first_step_reason = "energy_exhaustion"
                    if retention_constant0:
                        end_full = k + last_offset
                        if j == last_offset:
                            eue += p_req * delta_last
                        else:
                            eue += (
                                (prefix_req_kwh[end_full] - prefix_req_kwh[t])
                                + net_req_kw[end_full] * delta_last
                            )
                        break
                    eue += p_req * dt
                    continue

                req_kwh = p_req * dt
                if p_max0 < p_req - _EPS:
                    still_cont = False
                    p_cap = p_max0 * dt
                    served = p_cap if e_ac > p_cap else e_ac
                    step_power = e_ac > p_cap + _EPS
                    step_energy = e_ac <= p_cap + _EPS
                    if step_power:
                        saw_power = True
                    if step_energy:
                        saw_energy = True
                    if first_step_reason is None:
                        if step_power and step_energy:
                            first_step_reason = "power_then_energy"
                        elif step_power:
                            first_step_reason = "pcs_power_limit"
                        else:
                            first_step_reason = "energy_exhaustion"
                    e_cell = max(min_e_t, e_cell - served / eta0)
                    if req_kwh > served:
                        eue += req_kwh - served
                elif e_ac >= req_kwh - _EPS:
                    e_cell = max(min_e_t, e_cell - req_kwh / eta0)
                    if still_cont:
                        cont += dt
                else:
                    if still_cont:
                        cont += e_ac / p_req
                        still_cont = False
                    saw_energy = True
                    if first_step_reason is None:
                        first_step_reason = "energy_exhaustion"
                    eue += req_kwh - e_ac
                    e_cell = min_e_t

            cont_by_start[k] = cont
            eue_by_start[k] = eue
            comp = cont >= compliance_h_threshold and eue <= _CMP_TOL
            fr, br = _classify_window_reasons(
                compliant=comp,
                has_active_storage=True,
                first_step_reason=first_step_reason,
                saw_power_limit=saw_power,
                saw_energy_exhaust=saw_energy,
            )
            first_reason_by_start[k] = fr
            bottleneck_by_start[k] = br
            if comp:
                compliant_count += 1
            if _is_worse_window(cont, eue, k, worst_cont, worst_eue, worst_step):
                worst_step = k
                worst_cont = cont
                worst_eue = eue
    else:
        p_max_list = [s.rated_power_kw for s in active_storages]
        eta_list = [s.discharge_efficiency for s in active_storages]
        init_e_list = [s.initial_energy_kwh for s in active_storages]
        se_list = [s.stored_energy_kwh for s in active_storages]
        min_e_lists = [
            [s.effective_min_soc * s.capacity_kwh * r for r in s.capacity_retention]
            for s in active_storages
        ]

        for k in range(num_windows):
            e_cell_list = [
                init_e_list[b] if k == 0 else se_list[b][k - 1]
                for b in range(num_active)
            ]
            total_pre_ac = 0.0
            for b in range(num_active):
                avail_cell = e_cell_list[b] - min_e_lists[b][k]
                if avail_cell > 0.0:
                    total_pre_ac += avail_cell * eta_list[b]
            pre_ac_by_start[k] = total_pre_ac

            cont = 0.0
            eue = 0.0
            still_cont = True
            first_step_reason = None
            saw_power = False
            saw_energy = False

            for j in range(n_steps):
                t = k + j
                dt = delta_last if j == last_offset else step_hours
                p_req = net_req_kw[t]
                min_e_t = [min_e_lists[b][t] for b in range(num_active)]
                c_delta, e_delta, still_cont, step_p, step_e = _multi_storage_step(
                    e_cell_list, min_e_t, eta_list, p_max_list, p_req, dt, still_cont
                )
                if e_delta > _EPS or step_p or step_e:
                    if step_p:
                        saw_power = True
                    if step_e:
                        saw_energy = True
                    if first_step_reason is None:
                        if step_p and step_e:
                            first_step_reason = "power_then_energy"
                        elif step_p:
                            first_step_reason = "pcs_power_limit"
                        else:
                            first_step_reason = "energy_exhaustion"
                cont += c_delta
                eue += e_delta

            cont_by_start[k] = cont
            eue_by_start[k] = eue
            comp = cont >= compliance_h_threshold and eue <= _CMP_TOL
            fr, br = _classify_window_reasons(
                compliant=comp,
                has_active_storage=True,
                first_step_reason=first_step_reason,
                saw_power_limit=saw_power,
                saw_energy_exhaust=saw_energy,
            )
            first_reason_by_start[k] = fr
            bottleneck_by_start[k] = br
            if comp:
                compliant_count += 1
            if _is_worse_window(cont, eue, k, worst_cont, worst_eue, worst_step):
                worst_step = k
                worst_cont = cont
                worst_eue = eue

    # Collect top 10 worst windows cleanly without sorting 438k tuples fully unless small.
    top_limit = min(10, num_windows)
    top_indices: list[int] = []
    if num_windows <= 5000:
        ranked = sorted(
            range(num_windows),
            key=lambda idx: (round(cont_by_start[idx], 9), -round(eue_by_start[idx], 9), idx),
        )
        top_indices = ranked[:top_limit]
    else:
        for idx in range(num_windows):
            c_val = cont_by_start[idx]
            e_val = eue_by_start[idx]
            if len(top_indices) < top_limit or _is_worse_window(
                c_val,
                e_val,
                idx,
                cont_by_start[top_indices[-1]],
                eue_by_start[top_indices[-1]],
                top_indices[-1],
            ):
                pos = len(top_indices)
                while pos > 0 and _is_worse_window(
                    c_val,
                    e_val,
                    idx,
                    cont_by_start[top_indices[pos - 1]],
                    eue_by_start[top_indices[pos - 1]],
                    top_indices[pos - 1],
                ):
                    pos -= 1
                top_indices.insert(pos, idx)
                if len(top_indices) > top_limit:
                    top_indices.pop()

    top_worst: list[tuple[int, float, float, float, float, bool, str, str]] = []
    for idx in top_indices:
        end_full = idx + last_offset
        win_demand = (
            (prefix_req_kwh[end_full] - prefix_req_kwh[idx])
            + net_req_kw[end_full] * delta_last
        )
        c_val = cont_by_start[idx]
        e_val = eue_by_start[idx]
        comp = c_val >= compliance_h_threshold and e_val <= _CMP_TOL
        top_worst.append(
            (
                idx,
                c_val,
                e_val,
                pre_ac_by_start[idx],
                win_demand,
                comp,
                first_reason_by_start[idx],
                bottleneck_by_start[idx],
            )
        )

    return (
        cont_by_start,
        pre_ac_by_start,
        eue_by_start,
        first_reason_by_start,
        bottleneck_by_start,
        worst_step,
        worst_cont,
        worst_eue,
        compliant_count,
        top_worst,
    )


def _cluster_failing_events(
    *,
    cont_by_start: Sequence[float],
    eue_by_start: Sequence[float],
    first_reason_by_start: Sequence[str],
    bottleneck_by_start: Sequence[str],
    effective_h: float,
    start_year: int | None,
    step_hours: float,
    max_events: int = 50,
) -> tuple[int, list[list[Any]]]:
    """Cluster contiguous failing candidate start steps into outage-weakness events.

    Adjacent failing start steps k and k+1 correspond to overlapping sliding outage
    windows [k, k+n-1] and [k+1, k+n]; contiguous failing starts are grouped together
    (including across midnight boundaries) without losing individual window detail.
    """
    compliance_h_threshold = effective_h - _CMP_TOL
    clusters: list[tuple[int, int, int, float, float]] = []
    in_cluster = False
    c_start = 0
    c_worst = 0
    c_min_cont = math.inf
    c_max_eue = -1.0

    for k in range(len(cont_by_start)):
        c_val = cont_by_start[k]
        e_val = eue_by_start[k]
        is_fail = not (c_val >= compliance_h_threshold and e_val <= _CMP_TOL)
        if is_fail:
            if not in_cluster:
                in_cluster = True
                c_start = k
                c_worst = k
                c_min_cont = c_val
                c_max_eue = e_val
            elif _is_worse_window(c_val, e_val, k, c_min_cont, c_max_eue, c_worst):
                c_worst = k
                c_min_cont = c_val
                c_max_eue = e_val
        elif in_cluster:
            clusters.append((c_start, k - 1, c_worst, c_min_cont, c_max_eue))
            in_cluster = False
    if in_cluster:
        clusters.append(
            (c_start, len(cont_by_start) - 1, c_worst, c_min_cont, c_max_eue)
        )

    total_events = len(clusters)
    clusters.sort(key=lambda item: (round(item[3], 9), -round(item[4], 9), item[0]))
    rows: list[list[Any]] = []
    for event_id, (s_idx, e_idx, w_idx, min_c, max_e) in enumerate(
        clusters[:max_events], start=1
    ):
        s_ts = _step_to_timestamp_str(start_year, step_hours, s_idx)
        e_ts = _step_to_timestamp_str(start_year, step_hours, e_idx)
        crosses = False
        if start_year is not None:
            dt_s = datetime(start_year, 1, 1, 0, 0) + timedelta(
                seconds=round(s_idx * step_hours * 3600.0)
            )
            dt_e = datetime(start_year, 1, 1, 0, 0) + timedelta(
                seconds=round(e_idx * step_hours * 3600.0)
            )
            crosses = dt_s.date() != dt_e.date()
        cross_cell = (
            {"zh-CN": "是（跨午夜）", "en-US": "Yes (cross-midnight)"}
            if crosses
            else {"zh-CN": "否", "en-US": "No"}
        )
        rows.append(
            [
                event_id,
                int(s_idx),
                s_ts,
                int(e_idx),
                e_ts,
                int(e_idx - s_idx + 1),
                cross_cell,
                int(w_idx),
                round(min_c, 6),
                round(max_e, 6),
                _reason_label(first_reason_by_start[w_idx]),
                _reason_label(bottleneck_by_start[w_idx]),
            ]
        )
    return total_events, rows


def _downsample_worst_preserving(
    cont_by_start: Sequence[float],
    pre_ac_by_start: Sequence[float],
    eue_by_start: Sequence[float],
    *,
    max_points: int = 1000,
    threshold: int = 2000,
) -> tuple[list[str], list[float], list[float]]:
    """Build chart series, preserving worst backup dip per bucket when length exceeds threshold."""
    n = len(cont_by_start)
    if n <= threshold:
        return (
            [f"t{i}" for i in range(n)],
            [round(v, 6) for v in cont_by_start],
            [round(v, 6) for v in pre_ac_by_start],
        )
    x_vals: list[str] = []
    c_vals: list[float] = []
    e_vals: list[float] = []
    for b in range(max_points):
        lo = (b * n) // max_points
        hi = ((b + 1) * n) // max_points
        if hi <= lo:
            hi = lo + 1
        pick = lo
        for idx in range(lo + 1, hi):
            if _is_worse_window(
                cont_by_start[idx],
                eue_by_start[idx],
                idx,
                cont_by_start[pick],
                eue_by_start[pick],
                pick,
            ):
                pick = idx
        x_vals.append(f"t{pick}")
        c_vals.append(round(cont_by_start[pick], 6))
        e_vals.append(round(pre_ac_by_start[pick], 6))
    return x_vals, c_vals, e_vals


def evaluate(work_in: Path, work_out: Path) -> None:
    """Evaluate post-solve outage backup duration, EUE, and routine unserved critical load."""
    solution = _read_json(work_in / "solution.json")
    if not isinstance(solution, Mapping):
        raise TypeError("evaluator /work/in/solution.json must be a JSON object")

    request, parameters = _load_request_and_parameters(work_in)
    time_axis = request.get("time_axis") if isinstance(request.get("time_axis"), Mapping) else {}
    step_hours = float(time_axis.get("step_hours", 1.0))
    if not math.isfinite(step_hours) or step_hours <= 0.0:
        raise ValueError(f"time_axis.step_hours must be > 0, got {step_hours!r}")
    unit_conversions = (
        request.get("unit_conversions")
        if isinstance(request.get("unit_conversions"), Mapping)
        else {}
    )

    artifact_doc = _load_artifact_doc(request)
    devices_doc = (
        artifact_doc.get("devices") if isinstance(artifact_doc.get("devices"), Mapping) else {}
    )
    planning_doc = (
        artifact_doc.get("planning") if isinstance(artifact_doc.get("planning"), Mapping) else {}
    )
    port_network = (
        request.get("port_network") if isinstance(request.get("port_network"), Mapping) else {}
    )
    closed_ports: set[str] = {
        str(p) for p in (port_network.get("closed_ports") or ()) if isinstance(p, str)
    }

    outage_duration_hours = _float_param(
        parameters.get("outage_duration_hours"),
        name="outage_duration_hours",
        default=2.0,
    )
    if outage_duration_hours <= 0.0 or outage_duration_hours > 168.0:
        raise ValueError(
            f"outage_duration_hours must be in (0, 168], got {outage_duration_hours!r}"
        )

    emergency_min_soc = _optional_float_param(
        parameters.get("emergency_min_soc"),
        name="emergency_min_soc",
    )
    if emergency_min_soc is not None and (emergency_min_soc < 0.0 or emergency_min_soc > 1.0):
        raise ValueError(f"emergency_min_soc must be in [0, 1], got {emergency_min_soc!r}")

    explicit_loads = _device_ref_list(parameters.get("critical_load_devices"))
    explicit_storages = _device_ref_list(parameters.get("backup_storage_devices"))
    island_gen_instances = _device_ref_list(parameters.get("island_generation_devices"))

    loads_autodetected = False
    if explicit_loads:
        critical_load_instances = explicit_loads
    elif devices_doc:
        critical_load_instances = _autodetect_electric_devices(devices_doc, "load")
        loads_autodetected = True
    else:
        critical_load_instances = []

    storages_autodetected = False
    if explicit_storages:
        backup_storage_instances = explicit_storages
    elif devices_doc:
        backup_storage_instances = _autodetect_backup_storage_devices(devices_doc, closed_ports)
        storages_autodetected = True
    else:
        backup_storage_instances = []

    load_var_ids = _str_set(parameters.get("load_variable_ids"), ("electricity_in",))
    unserved_var_ids = _str_set(
        parameters.get("unserved_variable_ids"),
        ("unserved", "unserved_power", "curtailed_load"),
    )
    storage_energy_var_ids = _str_set(
        parameters.get("storage_energy_variable_ids"),
        ("stored_energy",),
    )
    island_gen_var_ids = _str_set(
        parameters.get("island_generation_variable_ids"),
        ("electric_out",),
    )

    solver_summary = solution.get("solver_summary") or {}
    feasible = bool(solver_summary.get("has_feasible_solution"))
    raw_series = solution.get("series") or {}

    step_count = 0
    series_by_inst_var: dict[tuple[str, str], Mapping[str, Any]] = {}
    if feasible and isinstance(raw_series, Mapping):
        for entry in raw_series.values():
            if not isinstance(entry, Mapping):
                continue
            vals = entry.get("values") or ()
            if len(vals) > step_count:
                step_count = len(vals)
            inst = str(entry.get("instance_id") or "")
            var = str(entry.get("variable_id") or "")
            if inst and var:
                series_by_inst_var[(inst, var)] = entry

    if step_count == 0:
        raw_pc = time_axis.get("point_count")
        step_count = max(1, int(raw_pc)) if isinstance(raw_pc, int) and raw_pc > 0 else 1

    solved_pvars, built_by_instance, scales_by_instance = _extract_solution_scalings(solution)
    pvar_map = _map_planning_variables(planning_doc)

    served_load_kw = [0.0] * step_count
    unserved_load_kw = [0.0] * step_count
    island_gen_kw = [0.0] * step_count
    matched_load_devices: set[str] = set()

    critical_load_set = set(critical_load_instances)
    island_gen_set = set(island_gen_instances)

    if feasible and isinstance(raw_series, Mapping):
        for entry in raw_series.values():
            if not isinstance(entry, Mapping):
                continue
            inst = str(entry.get("instance_id") or "")
            var = str(entry.get("variable_id") or "")
            unit = str(entry.get("unit") or "")
            scale = _power_to_kw_scale(unit, unit_conversions)
            if scale is None:
                continue
            vals = entry.get("values") or ()
            if inst in critical_load_set and built_by_instance.get(inst, True):
                if var in load_var_ids:
                    _accumulate_power_series(served_load_kw, vals, scale, label=f"{inst}.{var}")
                    matched_load_devices.add(inst)
                elif var in unserved_var_ids:
                    _accumulate_power_series(unserved_load_kw, vals, scale, label=f"{inst}.{var}")
            if inst in island_gen_set and var in island_gen_var_ids:
                if built_by_instance.get(inst, True):
                    _accumulate_power_series(island_gen_kw, vals, scale, label=f"{inst}.{var}")

    if feasible and critical_load_instances:
        unmatched_load_devices = [
            inst
            for inst in critical_load_instances
            if built_by_instance.get(inst, True) and inst not in matched_load_devices
        ]
        if unmatched_load_devices:
            raise ValueError(
                f"Built critical load device(s) {unmatched_load_devices!r} matched no "
                f"served-load power series with load_variable_ids={sorted(load_var_ids)!r} "
                "(unserved series alone cannot satisfy load matching)"
            )

    crit_load_kw = [served_load_kw[i] + unserved_load_kw[i] for i in range(step_count)]
    routine_unserved_kwh = round(sum(unserved_load_kw) * step_hours, 6)
    total_critical_demand_kwh = round(sum(crit_load_kw) * step_hours, 6)

    if feasible and explicit_storages and devices_doc:
        for inst in explicit_storages:
            if not built_by_instance.get(inst, True):
                continue
            dev_def = devices_doc.get(inst)
            if isinstance(dev_def, Mapping) and not _has_open_electric_discharge_port(
                inst, dev_def, closed_ports
            ):
                raise ValueError(
                    f"Explicit backup storage device {inst!r} has no open electric discharge "
                    "('out'/'bidirectional') port (all discharge ports are missing or listed in "
                    "port_network.closed_ports)"
                )

    raw_start_year = time_axis.get("start_year")
    start_year: int | None = (
        int(raw_start_year)
        if isinstance(raw_start_year, int) and not isinstance(raw_start_year, bool)
        else None
    )

    storage_units = _resolve_storage_units(
        storage_instances=backup_storage_instances,
        devices_doc=devices_doc,
        pvar_map=pvar_map,
        solved_pvars=solved_pvars,
        built_by_instance=built_by_instance,
        scales_by_instance=scales_by_instance,
        series_by_inst_var=series_by_inst_var,
        storage_energy_var_ids=storage_energy_var_ids,
        emergency_min_soc=emergency_min_soc,
        unit_conversions=unit_conversions,
        step_count=step_count,
        feasible=feasible,
        work_in=work_in,
        request=request,
    )

    horizon_hours = step_count * step_hours
    effective_h = min(outage_duration_hours, horizon_hours)

    worst_cont_h: float | None = None
    worst_eue_kwh: float | None = None
    worst_start_step: int | None = None
    compliant_share_pct: float | None = None
    num_windows = 0
    compliant_count = 0
    failing_event_count = 0
    failing_event_rows: list[list[Any]] = []
    top_worst_rows: list[list[Any]] = []
    chart_x_vals: list[str]
    chart_cont_vals: list[float | None]
    chart_pre_ac_vals: list[float | None]

    if feasible and matched_load_devices and total_critical_demand_kwh > _EPS:
        net_req_kw = [
            max(0.0, crit_load_kw[i] - island_gen_kw[i]) for i in range(step_count)
        ]
        (
            cont_by_start,
            pre_ac_by_start,
            eue_by_start,
            first_reason_by_start,
            bottleneck_by_start,
            w_step,
            w_cont,
            w_eue,
            compliant_count,
            top_worst,
        ) = _scan_outage_windows(
            net_req_kw=net_req_kw,
            storages=storage_units,
            step_hours=step_hours,
            effective_h=effective_h,
        )
        num_windows = len(cont_by_start)
        worst_cont_h = round(w_cont, 6)
        worst_eue_kwh = round(w_eue, 6)
        worst_start_step = int(w_step)
        compliant_share_pct = round((compliant_count / num_windows) * 100.0, 4)

        failing_event_count, failing_event_rows = _cluster_failing_events(
            cont_by_start=cont_by_start,
            eue_by_start=eue_by_start,
            first_reason_by_start=first_reason_by_start,
            bottleneck_by_start=bottleneck_by_start,
            effective_h=effective_h,
            start_year=start_year,
            step_hours=step_hours,
        )

        chart_x_vals, chart_cont_raw, chart_pre_ac_raw = _downsample_worst_preserving(
            cont_by_start, pre_ac_by_start, eue_by_start
        )
        chart_cont_vals = list(chart_cont_raw)
        chart_pre_ac_vals = list(chart_pre_ac_raw)

        for rank, (
            start_idx,
            c_h,
            e_kwh,
            pre_ac,
            win_dem,
            comp,
            first_reason,
            bottleneck_reason,
        ) in enumerate(top_worst, start=1):
            top_worst_rows.append(
                [
                    rank,
                    int(start_idx),
                    _step_to_timestamp_str(start_year, step_hours, int(start_idx)),
                    round(c_h, 6),
                    round(e_kwh, 6),
                    round(pre_ac, 6),
                    round(win_dem, 6),
                    {"zh-CN": "达标", "en-US": "Pass"}
                    if comp
                    else {"zh-CN": "未达标", "en-US": "Fail"},
                    _reason_label(first_reason),
                    _reason_label(bottleneck_reason),
                ]
            )
    else:
        chart_x_vals = ["t0"]
        chart_cont_vals = [None]
        init_usable_ac = sum(
            max(0.0, s.initial_energy_kwh - s.min_energy_kwh) * s.discharge_efficiency
            for s in storage_units
            if s.built and s.capacity_kwh > _EPS and s.rated_power_kw > _EPS
        )
        chart_pre_ac_vals = [round(init_usable_ac, 6)]

    # Storage disclosure table
    storage_rows: list[list[Any]] = []
    for s in storage_units:
        source_cell = (
            {"zh-CN": "emergency_min_soc 覆盖", "en-US": "emergency_min_soc override"}
            if s.min_soc_overridden
            else {"zh-CN": "设备自身 min_soc", "en-US": "Device min_soc"}
        )
        min_ret = min(s.capacity_retention)
        max_ret = max(s.capacity_retention)
        ret_range_cell: float | str = (
            round(min_ret, 6)
            if abs(max_ret - min_ret) <= _CMP_TOL
            else f"{round(min_ret, 4)}..{round(max_ret, 4)}"
        )
        storage_rows.append(
            [
                s.instance_id,
                {"zh-CN": "已建", "en-US": "Built"}
                if s.built
                else {"zh-CN": "未建", "en-US": "Not built"},
                round(s.capacity_kwh, 6),
                round(s.rated_power_kw, 6),
                round(s.discharge_efficiency, 6),
                round(s.device_min_soc, 6),
                round(s.effective_min_soc, 6),
                ret_range_cell,
                s.retention_source,
                source_cell,
            ]
        )
    if not storage_rows:
        storage_rows.append(
            [
                {"zh-CN": "无保供储能", "en-US": "No backup storage"},
                {"zh-CN": "-", "en-US": "-"},
                0.0,
                0.0,
                None,
                None,
                emergency_min_soc,
                None,
                "-",
                {"zh-CN": "未配置储能设备", "en-US": "No storage devices configured"},
            ]
        )

    # Scope & summary table
    def _device_list_cell(items: Sequence[str], *, autodetected: bool) -> dict[str, str]:
        if not items:
            return {"zh-CN": "无", "en-US": "None"}
        joined = ", ".join(items)
        if autodetected:
            return {"zh-CN": f"{joined}（自动识别）", "en-US": f"{joined} (auto-detected)"}
        return {"zh-CN": joined, "en-US": joined}

    emergency_soc_cell: float | dict[str, str] = (
        round(emergency_min_soc, 6)
        if emergency_min_soc is not None
        else {"zh-CN": "未覆盖（按设备 min_soc）", "en-US": "Unset (per-device min_soc)"}
    )
    scope_rows: list[list[Any]] = [
        [
            {"zh-CN": "目标停电保供时长", "en-US": "Target Outage Duration"},
            round(outage_duration_hours, 6),
            "h",
        ],
        [
            {"zh-CN": "实际考核窗口时长", "en-US": "Effective Outage Window"},
            round(effective_h, 6),
            "h",
        ],
        [
            {"zh-CN": "时间步长", "en-US": "Time Step Duration"},
            round(step_hours, 6),
            "h",
        ],
        [
            {"zh-CN": "扫描候选停电窗口数", "en-US": "Candidate Outage Windows"},
            num_windows,
            "1",
        ],
        [
            {"zh-CN": "达标停电窗口数", "en-US": "Compliant Outage Windows"},
            compliant_count,
            "1",
        ],
        [
            {
                "zh-CN": "连续未达标起点事件数（相邻滑动窗口重叠聚簇）",
                "en-US": "Contiguous Failing-Start Events (overlapping sliding windows)",
            },
            failing_event_count,
            "1",
        ],
        [
            {"zh-CN": "停电应急放电下限 SOC", "en-US": "Emergency Discharge Min SOC"},
            emergency_soc_cell,
            "1",
        ],
        [
            {"zh-CN": "关键负荷设备", "en-US": "Critical Load Devices"},
            _device_list_cell(critical_load_instances, autodetected=loads_autodetected),
            "-",
        ],
        [
            {"zh-CN": "保供储能设备", "en-US": "Backup Storage Devices"},
            _device_list_cell(backup_storage_instances, autodetected=storages_autodetected),
            "-",
        ],
        [
            {"zh-CN": "孤岛可用电源设备", "en-US": "Island Generation Devices"},
            _device_list_cell(island_gen_instances, autodetected=False),
            "-",
        ],
    ]

    # Bilingual summary text
    if not feasible:
        summary_zh = "基准求解无可行解，停电保供指标不可用（输出 null）。"
        summary_en = "No feasible baseline solution; outage backup KPIs are unavailable (null)."
    elif worst_cont_h is None:
        summary_zh = (
            "未配置已建关键电负荷或关键负荷总需求为 0 kWh，"
            "停电保供指标如实输出 null（不伪造 100%）。"
        )
        summary_en = (
            "No built critical electric load configured or total critical demand is 0 kWh; "
            "outage backup KPIs are honestly reported as null."
        )
    else:
        soc_note_zh = (
            f"应急下限 emergency_min_soc={round(emergency_min_soc, 4)}"
            if emergency_min_soc is not None
            else "沿用各储能设备自身 min_soc"
        )
        soc_note_en = (
            f"emergency_min_soc={round(emergency_min_soc, 4)}"
            if emergency_min_soc is not None
            else "using per-device min_soc"
        )
        summary_zh = (
            f"按 {round(effective_h, 4)} h 停电窗口扫描 {num_windows} 个候选起点（{soc_note_zh}）："
            f"最差连续保供 {worst_cont_h} h，最不利窗口缺供电量 {worst_eue_kwh} kWh"
            f"（起点步 t{worst_start_step}），达标窗口占比 {compliant_share_pct}%；"
            f"常规未供电量 {routine_unserved_kwh} kWh / 关键负荷总需求 {total_critical_demand_kwh} kWh。"
        )
        summary_en = (
            f"Scanned {num_windows} candidate {round(effective_h, 4)} h outage windows ({soc_note_en}): "
            f"worst continuous backup {worst_cont_h} h, worst window EUE {worst_eue_kwh} kWh "
            f"(start step t{worst_start_step}), compliant share {compliant_share_pct}%; "
            f"routine unserved {routine_unserved_kwh} kWh / critical demand {total_critical_demand_kwh} kWh."
        )

    report = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": {
            "zh-CN": "停电保供与可靠性评价报告",
            "en-US": "Outage Backup & Reliability Report",
        },
        "evaluator": PLUGIN_REF,
        "summary": {
            "zh-CN": summary_zh,
            "en-US": summary_en,
        },
        "metrics": [
            {
                "id": "worst_continuous_backup_hours",
                "label": {
                    "zh-CN": "最差连续可保障时长",
                    "en-US": "Worst Continuous Backup Hours",
                },
                "value": worst_cont_h,
                "unit": "h",
            },
            {
                "id": "worst_window_eue_kwh",
                "label": {
                    "zh-CN": "最不利窗口缺供电量",
                    "en-US": "Worst Window Expected Unserved Energy (EUE)",
                },
                "value": worst_eue_kwh,
                "unit": "kWh",
            },
            {
                "id": "worst_outage_start_step",
                "label": {
                    "zh-CN": "最不利停电起点步号",
                    "en-US": "Worst Outage Start Step",
                },
                "value": worst_start_step,
                "unit": "1",
            },
            {
                "id": "compliant_window_share_pct",
                "label": {
                    "zh-CN": "达标停电窗口占比",
                    "en-US": "Compliant Outage Window Share",
                },
                "value": compliant_share_pct,
                "unit": "%",
            },
            {
                "id": "routine_unserved_kwh",
                "label": {
                    "zh-CN": "常规调度未供电量",
                    "en-US": "Routine Unserved Energy",
                },
                "value": routine_unserved_kwh,
                "unit": "kWh",
            },
            {
                "id": "total_critical_demand_kwh",
                "label": {
                    "zh-CN": "关键负荷总需求电量",
                    "en-US": "Total Critical Load Demand",
                },
                "value": total_critical_demand_kwh,
                "unit": "kWh",
            },
        ],
        "charts": [
            {
                "id": "outage_backup_profile",
                "title": {
                    "zh-CN": "逐候选停电起点连续保供时长与前置可用交流电量",
                    "en-US": "Stepwise Continuous Backup Hours & Pre-Outage Usable AC Energy",
                },
                "x_label": {"zh-CN": "候选停电起点步", "en-US": "Candidate Outage Start Step"},
                "y_label": {
                    "zh-CN": "连续保供时长 / 前置可用交流电量",
                    "en-US": "Backup Hours / Usable AC Energy",
                },
                "y_unit": "h",
                "chart_type": "line",
                "x_values": chart_x_vals,
                "series": [
                    {
                        "id": "continuous_backup_hours",
                        "label": {
                            "zh-CN": "连续保供时长",
                            "en-US": "Continuous Backup Hours",
                        },
                        "unit": "h",
                        "values": chart_cont_vals,
                    },
                    {
                        "id": "pre_outage_usable_ac_kwh",
                        "label": {
                            "zh-CN": "前置可用交流电量",
                            "en-US": "Pre-Outage Usable AC Energy",
                        },
                        "unit": "kWh",
                        "values": chart_pre_ac_vals,
                    },
                ],
            }
        ],
        "tables": [
            {
                "id": "reliability_scope_summary",
                "title": {
                    "zh-CN": "保供校核口径与汇总",
                    "en-US": "Reliability Scope & Summary",
                },
                "columns": [
                    {"id": "item", "label": {"zh-CN": "校核项", "en-US": "Item"}},
                    {"id": "value", "label": {"zh-CN": "数值 / 配置", "en-US": "Value / Setting"}},
                    {"id": "unit", "label": {"zh-CN": "单位", "en-US": "Unit"}},
                ],
                "rows": scope_rows,
            },
            {
                "id": "backup_storage_config",
                "title": {
                    "zh-CN": "保供储能有效参数与应急下限披露",
                    "en-US": "Backup Storage Effective Parameters & Emergency SOC Disclosure",
                },
                "columns": [
                    {
                        "id": "instance_id",
                        "label": {"zh-CN": "储能实例", "en-US": "Storage Instance"},
                    },
                    {
                        "id": "built",
                        "label": {"zh-CN": "已建状态", "en-US": "Built Status"},
                    },
                    {
                        "id": "capacity_kwh",
                        "label": {"zh-CN": "有效容量", "en-US": "Effective Capacity"},
                        "unit": "kWh",
                    },
                    {
                        "id": "rated_power_kw",
                        "label": {"zh-CN": "最大放电功率", "en-US": "Max Discharge Power"},
                        "unit": "kW",
                    },
                    {
                        "id": "discharge_efficiency",
                        "label": {"zh-CN": "放电效率", "en-US": "Discharge Efficiency"},
                        "unit": "1",
                    },
                    {
                        "id": "device_min_soc",
                        "label": {"zh-CN": "设备常规最小 SOC", "en-US": "Device Min SOC"},
                        "unit": "1",
                    },
                    {
                        "id": "effective_min_soc",
                        "label": {"zh-CN": "停电生效最小 SOC", "en-US": "Effective Outage Min SOC"},
                        "unit": "1",
                    },
                    {
                        "id": "capacity_retention",
                        "label": {"zh-CN": "容量保持率", "en-US": "Capacity Retention"},
                        "unit": "1",
                    },
                    {
                        "id": "retention_source",
                        "label": {"zh-CN": "保持率来源", "en-US": "Retention Source"},
                    },
                    {
                        "id": "min_soc_source",
                        "label": {"zh-CN": "下限来源", "en-US": "Min SOC Source"},
                    },
                ],
                "rows": storage_rows,
            },
            {
                "id": "failing_outage_events",
                "title": {
                    "zh-CN": "连续未达标停电起点事件聚簇（注：相邻滑动停电窗口存在重叠）",
                    "en-US": "Contiguous Failing Outage-Start Event Clusters (note: adjacent sliding windows overlap)",
                },
                "columns": [
                    {"id": "event_id", "label": {"zh-CN": "事件编号", "en-US": "Event ID"}},
                    {
                        "id": "start_step",
                        "label": {"zh-CN": "起止首步", "en-US": "First Failing Step"},
                        "unit": "1",
                    },
                    {
                        "id": "start_time",
                        "label": {"zh-CN": "首步公历时间", "en-US": "First Timestamp"},
                    },
                    {
                        "id": "end_step",
                        "label": {"zh-CN": "起止末步", "en-US": "Last Failing Step"},
                        "unit": "1",
                    },
                    {
                        "id": "end_time",
                        "label": {"zh-CN": "末步公历时间", "en-US": "Last Timestamp"},
                    },
                    {
                        "id": "failing_start_count",
                        "label": {"zh-CN": "未达标起点数", "en-US": "Failing Starts"},
                        "unit": "1",
                    },
                    {
                        "id": "crosses_midnight",
                        "label": {"zh-CN": "是否跨午夜", "en-US": "Crosses Midnight"},
                    },
                    {
                        "id": "worst_start_step",
                        "label": {"zh-CN": "事件内最差起点步", "en-US": "Worst Start Step"},
                        "unit": "1",
                    },
                    {
                        "id": "min_backup_hours",
                        "label": {"zh-CN": "最低连续保供时长", "en-US": "Min Backup Hours"},
                        "unit": "h",
                    },
                    {
                        "id": "max_window_eue_kwh",
                        "label": {"zh-CN": "最大窗口缺供电量", "en-US": "Max Window EUE"},
                        "unit": "kWh",
                    },
                    {
                        "id": "first_deficit_reason",
                        "label": {"zh-CN": "首次失供原因", "en-US": "First Deficit Reason"},
                    },
                    {
                        "id": "window_bottleneck_reasons",
                        "label": {"zh-CN": "全窗限制因素", "en-US": "Window Bottleneck Reasons"},
                    },
                ],
                "rows": failing_event_rows,
            },
            {
                "id": "worst_outage_windows",
                "title": {
                    "zh-CN": "最不利停电窗口明细（前 10 个）",
                    "en-US": "Worst Outage Windows (Top 10)",
                },
                "columns": [
                    {"id": "rank", "label": {"zh-CN": "排名", "en-US": "Rank"}},
                    {
                        "id": "start_step",
                        "label": {"zh-CN": "停电起点步", "en-US": "Outage Start Step"},
                        "unit": "1",
                    },
                    {
                        "id": "start_time",
                        "label": {"zh-CN": "起点公历时间", "en-US": "Start Timestamp"},
                    },
                    {
                        "id": "continuous_backup_hours",
                        "label": {"zh-CN": "连续保供时长", "en-US": "Continuous Backup Hours"},
                        "unit": "h",
                    },
                    {
                        "id": "window_eue_kwh",
                        "label": {"zh-CN": "窗口缺供电量 (EUE)", "en-US": "Window EUE"},
                        "unit": "kWh",
                    },
                    {
                        "id": "pre_outage_usable_ac_kwh",
                        "label": {"zh-CN": "前置可用交流电量", "en-US": "Pre-Outage Usable AC Energy"},
                        "unit": "kWh",
                    },
                    {
                        "id": "window_net_demand_kwh",
                        "label": {"zh-CN": "窗口净需储能电量", "en-US": "Window Net Storage Demand"},
                        "unit": "kWh",
                    },
                    {
                        "id": "compliant",
                        "label": {"zh-CN": "是否达标", "en-US": "Compliant"},
                    },
                    {
                        "id": "first_deficit_reason",
                        "label": {"zh-CN": "首次失供原因", "en-US": "First Deficit Reason"},
                    },
                    {
                        "id": "window_bottleneck_reasons",
                        "label": {"zh-CN": "全窗限制因素", "en-US": "Window Bottleneck Reasons"},
                    },
                ],
                "rows": top_worst_rows,
            },
        ],
    }

    (work_out / "evaluation_report.json").write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)
    evaluate(work_in, work_out)


if __name__ == "__main__":
    main()
