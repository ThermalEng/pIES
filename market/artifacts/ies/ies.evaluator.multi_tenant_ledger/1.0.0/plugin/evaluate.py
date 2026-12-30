"""Multi-Tenant Billing & Green Attribution Evaluator (`ies.evaluator.multi_tenant_ledger@1.0.0`).

Implements Recipe 6 and Benchmark A deterministic post-solve billing, Document 688
per-step tenant green-power attribution, shared-storage continuous carryover audit
(Pro-rata SOC pooling default vs green_priority single-step comparison), optional
solver linear source-split comparison, and park-consolidated zero-offset settlement.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PLUGIN_REF = "ies.evaluator.multi_tenant_ledger@1.0.0"

_EPS = 1e-12
_CMP_TOL = 1e-9

RENEWABLE_PROTOTYPE_IDS: frozenset[str] = frozenset(
    {
        "ies.device.pv",
        "ies.device.wind_turbine",
        "ies.device.solar_pv_sample",
    }
)

_CAPACITY_PROP_CANDIDATES = (
    "capacity_kwh",
    "rated_capacity_kwh",
    "energy_capacity_kwh",
    "capacity",
)
_SOURCE_KEYS = ("local_green", "external_green", "grid")


@dataclass(frozen=True, slots=True)
class TenantSpec:
    """Resolved tenant configuration and internal billing tariffs."""

    tenant_id: str
    name: str
    load_devices: tuple[str, ...]
    green_tariff: float
    external_green_tariff: float
    grid_tariff: float
    fixed_annual_fee: float


@dataclass(frozen=True, slots=True)
class StorageDeviceSpec:
    """Resolved shared storage physical parameters and dispatch series."""

    instance_id: str
    built: bool
    capacity_kwh: float
    initial_soc: float
    charge_efficiency: float
    discharge_efficiency: float
    charge_kwh: list[float]
    discharge_kwh: list[float]
    stored_energy_kwh: list[float] | None

    @property
    def initial_energy_kwh(self) -> float:
        return self.initial_soc * self.capacity_kwh


@dataclass(frozen=True, slots=True)
class AnnualAuditRecord:
    """Per-operation-year physical, carryover, and tenant breakdown under one discharge rule."""

    year_index: int
    start_step: int
    end_step: int
    available_local_green_kwh: float
    actual_local_green_kwh: float
    curtailment_kwh: float
    physical_self_consumed_kwh: float
    local_green_export_kwh: float
    grid_export_kwh: float
    total_tenant_demand_kwh: float
    delivered_local_green_kwh: float
    delivered_external_green_kwh: float
    delivered_grid_kwh: float
    storage_charge_loss_kwh: float
    storage_discharge_loss_kwh: float
    storage_round_trip_loss_kwh: float
    local_green_storage_loss_kwh: float
    soc_start: dict[str, float]
    soc_end: dict[str, float]
    carryover_delta: dict[str, float]
    tenant_demand_kwh: dict[str, float]
    tenant_delivered_local_green_kwh: dict[str, float]
    tenant_delivered_external_green_kwh: dict[str, float]
    tenant_delivered_grid_kwh: dict[str, float]
    self_consumption_rate_pct: float | None
    delivered_green_share_pct: float | None
    grid_export_share_pct: float | None


@dataclass(frozen=True, slots=True)
class SimulationResult:
    """Full-horizon deterministic carryover audit result under one discharge rule."""

    rule: str
    annual: list[AnnualAuditRecord]
    total_available_local_green_kwh: float
    total_actual_local_green_kwh: float
    total_curtailment_kwh: float
    total_physical_self_consumed_kwh: float
    total_local_green_export_kwh: float
    total_grid_export_kwh: float
    total_tenant_demand_kwh: float
    total_delivered_local_green_kwh: float
    total_delivered_external_green_kwh: float
    total_delivered_grid_kwh: float
    total_storage_charge_loss_kwh: float
    total_storage_discharge_loss_kwh: float
    total_storage_round_trip_loss_kwh: float
    total_local_green_storage_loss_kwh: float
    initial_soc_by_source: dict[str, float]
    final_soc_by_source: dict[str, float]
    total_carryover_delta: dict[str, float]
    tenant_totals: dict[str, dict[str, float]]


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


def _parse_artifact_doc(request: Mapping[str, Any]) -> dict[str, Any]:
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


def _str_list(raw: Any, default: tuple[str, ...]) -> tuple[str, ...]:
    if raw is None:
        return default
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        raise ValueError(f"Selector parameter must be a list of non-empty strings: {raw!r}")
    return tuple(raw)


def _device_ref_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"Device reference list must be a list: {raw!r}")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if (
            isinstance(item, Mapping)
            and isinstance(item.get("instance_id"), str)
            and item["instance_id"]
        ):
            inst = item["instance_id"]
            if inst not in seen:
                seen.add(inst)
                out.append(inst)
        else:
            raise ValueError(f"Invalid device reference entry: {item!r}")
    return out


def _float_param(raw: Any, *, name: str, default: float, min_val: float = 0.0) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"Parameter {name!r} must be a finite number: {raw!r}")
    val = float(raw)
    if not math.isfinite(val) or val < min_val:
        raise ValueError(f"Parameter {name!r} must be >= {min_val}: {raw!r}")
    return val


def _optional_float_param(
    raw: Any,
    *,
    name: str,
    min_val: float = 0.0,
    max_val: float | None = None,
) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"Parameter {name!r} must be a finite number or null: {raw!r}")
    val = float(raw)
    if not math.isfinite(val) or val < min_val:
        raise ValueError(f"Parameter {name!r} must be >= {min_val}: {raw!r}")
    if max_val is not None and val > max_val:
        raise ValueError(f"Parameter {name!r} must be <= {max_val}: {raw!r}")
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
    fallback = {"W": 0.001, "kW": 1.0, "MW": 1000.0, "GW": 1_000_000.0}
    return fallback.get(unit)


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
    fallback = {
        "Wh": 0.001,
        "kWh": 1.0,
        "MWh": 1000.0,
        "GWh": 1_000_000.0,
        "MJ": 1.0 / 3.6,
        "GJ": 1000.0 / 3.6,
    }
    return fallback.get(unit)


def _dimensionless_scale(unit: str, unit_conversions: Mapping[str, Any]) -> float:
    spec = unit_conversions.get(unit)
    if isinstance(spec, Mapping) and "to_si" in spec:
        dims = spec.get("dims")
        if dims is None or dims == {}:
            return float(spec["to_si"])
    if unit in ("", "1", "-"):
        return 1.0
    if unit == "%":
        return 0.01
    raise ValueError(f"Unsupported dimensionless unit {unit!r}")


def _convert_series_to_kwh(
    values: Sequence[float],
    unit: str,
    step_hours: float,
    unit_conversions: Mapping[str, Any],
) -> list[float]:
    power_scale = _power_to_kw_scale(unit, unit_conversions)
    if power_scale is not None:
        mult = power_scale * step_hours
        return [float(v) * mult for v in values]
    energy_scale = _energy_to_kwh_scale(unit, unit_conversions)
    if energy_scale is not None:
        return [float(v) * energy_scale for v in values]
    raise ValueError(f"Cannot convert series with unit {unit!r} to kWh")


def _convert_energy_scalar_to_kwh(
    value: float,
    unit: str,
    unit_conversions: Mapping[str, Any],
) -> float:
    scale = _energy_to_kwh_scale(unit, unit_conversions)
    if scale is None:
        raise ValueError(f"Cannot convert scalar energy unit {unit!r} to kWh")
    return float(value) * scale


def _is_electric_carrier(carrier: Any) -> bool:
    c = str(carrier or "").strip().lower()
    return c == "electricity" or c.startswith("electricity_") or c.startswith("electric")


def _has_electric_interface(
    dev: Mapping[str, Any],
    model: Mapping[str, Any] | None = None,
    allowed_types: tuple[str, ...] = ("in", "out", "bidirectional"),
) -> bool:
    for container in (model, dev):
        if not isinstance(container, Mapping):
            continue
        ifaces = container.get("interfaces")
        if not isinstance(ifaces, Mapping):
            continue
        for iface in ifaces.values():
            if not isinstance(iface, Mapping):
                continue
            if str(iface.get("type") or "") in allowed_types and _is_electric_carrier(
                iface.get("carrier")
            ):
                return True
    return False


def _is_renewable_device(dev: Mapping[str, Any]) -> bool:
    proto = dev.get("source_prototype")
    if isinstance(proto, Mapping) and str(proto.get("id") or "") in RENEWABLE_PROTOTYPE_IDS:
        return True
    extensions = dev.get("extensions")
    if isinstance(extensions, Mapping):
        proto_tags = extensions.get("ies.prototype_tags")
        if isinstance(proto_tags, (list, tuple)):
            if any(isinstance(t, str) and t.strip().lower() == "renewable" for t in proto_tags):
                return True
    return False


def _resolve_annual_boundaries(
    time_axis: Mapping[str, Any],
    step_count: int,
) -> list[tuple[int, int, int]]:
    raw_bounds = time_axis.get("annual_boundaries")
    if isinstance(raw_bounds, list) and raw_bounds:
        out: list[tuple[int, int, int]] = []
        for idx, pair in enumerate(raw_bounds, start=1):
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(f"Invalid time_axis.annual_boundaries[{idx - 1}]: {pair!r}")
            lo = max(0, min(int(pair[0]), step_count))
            hi = max(lo, min(int(pair[1]), step_count))
            if hi > lo:
                out.append((idx, lo, hi))
        if out:
            return out
    return [(1, 0, step_count)]


def _extract_solution_scalings(
    solution: Mapping[str, Any],
) -> tuple[dict[str, tuple[float, str]], dict[str, bool], dict[str, list[tuple[float, str]]]]:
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
            if (
                isinstance(pid, str)
                and pid
                and isinstance(val, (int, float))
                and not isinstance(val, bool)
            ):
                solved_pvars[pid] = (float(val), str(unit or "1"))

    raw_units = solution.get("construction_units")
    if isinstance(raw_units, list):
        for unit_entry in raw_units:
            if not isinstance(unit_entry, Mapping):
                continue
            inst = unit_entry.get("instance_id")
            if not isinstance(inst, str) or not inst:
                continue
            built = bool(unit_entry.get("built", True))
            built_by_instance[inst] = built
            scales = unit_entry.get("scales")
            if isinstance(scales, list):
                inst_scales: list[tuple[float, str]] = []
                for sc in scales:
                    if not isinstance(sc, Mapping):
                        continue
                    pid = sc.get("planning_variable_id")
                    val = sc.get("value")
                    u = sc.get("unit")
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        inst_scales.append((float(val), str(u or "1")))
                        if isinstance(pid, str) and pid and pid not in solved_pvars:
                            solved_pvars[pid] = (float(val), str(u or "1"))
                if inst_scales:
                    scales_by_instance[inst] = inst_scales

    return solved_pvars, built_by_instance, scales_by_instance


def _resolve_device_property_value(
    inst: str,
    prop_names: Sequence[str],
    artifact_devices: Mapping[str, Any],
    planning_vars_doc: Mapping[str, Any],
    solved_pvars: Mapping[str, tuple[float, str]],
) -> tuple[float, str] | None:
    for prop in prop_names:
        for pid, pv in planning_vars_doc.items():
            if not isinstance(pv, Mapping):
                continue
            if pv.get("device_ref") == inst and pv.get("parameter") == prop:
                if pid in solved_pvars:
                    return solved_pvars[pid]
        dev = artifact_devices.get(inst)
        if not isinstance(dev, Mapping):
            continue
        props = dev.get("properties")
        if not isinstance(props, Mapping):
            continue
        pdef = props.get(prop)
        if isinstance(pdef, Mapping):
            raw_val = pdef.get("value")
            if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
                return float(raw_val), str(pdef.get("unit") or "1")
        elif isinstance(pdef, (int, float)) and not isinstance(pdef, bool):
            return float(pdef), "1"
    return None


def _index_solution_series(
    solution: Mapping[str, Any],
) -> tuple[dict[tuple[str, str], Mapping[str, Any]], int]:
    raw_series = solution.get("series")
    if not isinstance(raw_series, Mapping):
        return {}, 0
    by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    step_count = 0
    for entry in raw_series.values():
        if not isinstance(entry, Mapping):
            continue
        inst = entry.get("instance_id")
        var_id = entry.get("variable_id")
        vals = entry.get("values")
        if isinstance(inst, str) and isinstance(var_id, str) and isinstance(vals, list):
            by_key[(inst, var_id)] = entry
            if step_count == 0:
                step_count = len(vals)
            elif len(vals) != step_count:
                raise ValueError(
                    f"Inconsistent series length for {inst}.{var_id}: "
                    f"{len(vals)} != {step_count}"
                )
    return by_key, step_count


def _sum_device_series_kwh(
    instances: Sequence[str],
    variable_ids: Sequence[str],
    series_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
    step_count: int,
    step_hours: float,
    unit_conversions: Mapping[str, Any],
    *,
    require_each_built: bool = False,
    built_by_instance: Mapping[str, bool] | None = None,
    label: str = "device",
) -> list[float]:
    total = [0.0] * step_count
    for inst in instances:
        is_built = True if built_by_instance is None else built_by_instance.get(inst, True)
        if not is_built:
            continue
        matched = False
        for var_id in variable_ids:
            entry = series_by_key.get((inst, var_id))
            if entry is None:
                continue
            vals = _convert_series_to_kwh(
                entry["values"],
                str(entry.get("unit") or "kW"),
                step_hours,
                unit_conversions,
            )
            for t in range(step_count):
                total[t] += max(0.0, vals[t])
            matched = True
        if require_each_built and not matched:
            raise ValueError(
                f"Built {label} device {inst!r} matched no series in {list(variable_ids)!r}"
            )
    return total


def _resolve_system_series_entry(
    key: str,
    system_series: Mapping[str, Any],
) -> Mapping[str, Any]:
    if key in system_series and isinstance(system_series[key], Mapping):
        return system_series[key]
    by_bv: list[Mapping[str, Any]] = []
    by_var: list[Mapping[str, Any]] = []
    for entry in system_series.values():
        if not isinstance(entry, Mapping):
            continue
        block = str(entry.get("block") or "")
        var = str(entry.get("variable") or "")
        if f"{block}.{var}" == key or f"{block}__{var}" == key:
            by_bv.append(entry)
        elif var == key:
            by_var.append(entry)
    if len(by_bv) == 1:
        return by_bv[0]
    if len(by_var) == 1:
        return by_var[0]
    raise ValueError(
        f"Configured solver_source_split series {key!r} not found uniquely in solution.system_series"
    )


def _resolve_storage_specs(
    storage_ids: Sequence[str],
    artifact_devices: Mapping[str, Any],
    planning_vars_doc: Mapping[str, Any],
    solved_pvars: Mapping[str, tuple[float, str]],
    built_by_instance: Mapping[str, bool],
    scales_by_instance: Mapping[str, list[tuple[float, str]]],
    series_by_key: Mapping[tuple[str, str], Mapping[str, Any]],
    charge_var_ids: Sequence[str],
    discharge_var_ids: Sequence[str],
    energy_var_ids: Sequence[str],
    step_count: int,
    step_hours: float,
    unit_conversions: Mapping[str, Any],
) -> list[StorageDeviceSpec]:
    specs: list[StorageDeviceSpec] = []
    for inst in storage_ids:
        built = built_by_instance.get(inst, True)
        if not built:
            specs.append(
                StorageDeviceSpec(
                    instance_id=inst,
                    built=False,
                    capacity_kwh=0.0,
                    initial_soc=0.0,
                    charge_efficiency=1.0,
                    discharge_efficiency=1.0,
                    charge_kwh=[0.0] * step_count,
                    discharge_kwh=[0.0] * step_count,
                    stored_energy_kwh=[0.0] * step_count,
                )
            )
            continue

        cap_resolved = _resolve_device_property_value(
            inst, _CAPACITY_PROP_CANDIDATES, artifact_devices, planning_vars_doc, solved_pvars
        )
        capacity_kwh = 0.0
        if cap_resolved is not None:
            capacity_kwh = _convert_energy_scalar_to_kwh(
                cap_resolved[0], cap_resolved[1], unit_conversions
            )
        elif inst in scales_by_instance:
            energy_scales = [
                _convert_energy_scalar_to_kwh(v, u, unit_conversions)
                for v, u in scales_by_instance[inst]
                if _energy_to_kwh_scale(u, unit_conversions) is not None
            ]
            if len(energy_scales) == 1:
                capacity_kwh = energy_scales[0]

        init_soc_res = _resolve_device_property_value(
            inst, ("initial_soc",), artifact_devices, planning_vars_doc, solved_pvars
        )
        initial_soc = 0.0
        if init_soc_res is not None:
            initial_soc = init_soc_res[0] * _dimensionless_scale(init_soc_res[1], unit_conversions)
        if initial_soc < -_EPS or initial_soc > 1.0 + _EPS:
            raise ValueError(f"Storage {inst!r} initial_soc out of [0, 1]: {initial_soc}")
        initial_soc = max(0.0, min(1.0, initial_soc))

        eta_c_res = _resolve_device_property_value(
            inst, ("charge_efficiency",), artifact_devices, planning_vars_doc, solved_pvars
        )
        eta_c = 1.0
        if eta_c_res is not None:
            eta_c = eta_c_res[0] * _dimensionless_scale(eta_c_res[1], unit_conversions)
        if eta_c <= 0.0 or eta_c > 1.0 + _EPS:
            raise ValueError(f"Storage {inst!r} charge_efficiency out of (0, 1]: {eta_c}")
        eta_c = min(1.0, eta_c)

        eta_d_res = _resolve_device_property_value(
            inst, ("discharge_efficiency",), artifact_devices, planning_vars_doc, solved_pvars
        )
        eta_d = 1.0
        if eta_d_res is not None:
            eta_d = eta_d_res[0] * _dimensionless_scale(eta_d_res[1], unit_conversions)
        if eta_d <= 0.0 or eta_d > 1.0 + _EPS:
            raise ValueError(f"Storage {inst!r} discharge_efficiency out of (0, 1]: {eta_d}")
        eta_d = min(1.0, eta_d)

        charge_kwh = [0.0] * step_count
        discharge_kwh = [0.0] * step_count
        charge_matched = False
        discharge_matched = False
        for var_id in charge_var_ids:
            entry = series_by_key.get((inst, var_id))
            if entry is not None:
                vals = _convert_series_to_kwh(
                    entry["values"], str(entry.get("unit") or "kW"), step_hours, unit_conversions
                )
                for t in range(step_count):
                    charge_kwh[t] += max(0.0, vals[t])
                charge_matched = True
                break
        for var_id in discharge_var_ids:
            entry = series_by_key.get((inst, var_id))
            if entry is not None:
                vals = _convert_series_to_kwh(
                    entry["values"], str(entry.get("unit") or "kW"), step_hours, unit_conversions
                )
                for t in range(step_count):
                    discharge_kwh[t] += max(0.0, vals[t])
                discharge_matched = True
                break

        stored_energy_kwh: list[float] | None = None
        for var_id in energy_var_ids:
            entry = series_by_key.get((inst, var_id))
            if entry is not None:
                stored_energy_kwh = _convert_series_to_kwh(
                    entry["values"], str(entry.get("unit") or "kWh"), step_hours, unit_conversions
                )
                break

        if capacity_kwh > _EPS and (not charge_matched or not discharge_matched):
            raise ValueError(
                f"Built positive-capacity storage {inst!r} must provide both charge "
                f"({list(charge_var_ids)!r}) and discharge ({list(discharge_var_ids)!r}) series"
            )

        specs.append(
            StorageDeviceSpec(
                instance_id=inst,
                built=True,
                capacity_kwh=capacity_kwh,
                initial_soc=initial_soc,
                charge_efficiency=eta_c,
                discharge_efficiency=eta_d,
                charge_kwh=charge_kwh,
                discharge_kwh=discharge_kwh,
                stored_energy_kwh=stored_energy_kwh,
            )
        )
    return specs


def _run_carryover_simulation(
    *,
    rule: str,
    step_count: int,
    annual_bounds: Sequence[tuple[int, int, int]],
    tenants: Sequence[TenantSpec],
    tenant_load_series: Mapping[str, list[float]],
    local_green_gen: Sequence[float],
    local_green_curt: Sequence[float],
    ext_green_in: Sequence[float],
    grid_export: Sequence[float],
    storages: Sequence[StorageDeviceSpec],
) -> SimulationResult:
    """Run deterministic step-by-step storage source carryover & Document 688 attribution."""
    # Per-storage per-source cell inventories initialized BEFORE step 0.
    # Zero-greenwashing rule: 100% of initial_soc * capacity_kwh belongs to non-green grid.
    inv: list[dict[str, float]] = [
        {
            "local_green": 0.0,
            "external_green": 0.0,
            "grid": st.initial_energy_kwh,
        }
        for st in storages
    ]
    initial_soc_by_source = {
        s: sum(b_inv[s] for b_inv in inv) for s in _SOURCE_KEYS
    }

    annual_records: list[AnnualAuditRecord] = []
    tenant_totals: dict[str, dict[str, float]] = {
        tn.tenant_id: {
            "demand_kwh": 0.0,
            "delivered_local_green_kwh": 0.0,
            "delivered_external_green_kwh": 0.0,
            "delivered_grid_kwh": 0.0,
        }
        for tn in tenants
    }

    for year_idx, lo, hi in annual_bounds:
        soc_start = {s: sum(b_inv[s] for b_inv in inv) for s in _SOURCE_KEYS}

        y_avail_loc = 0.0
        y_act_loc = 0.0
        y_curt = 0.0
        y_phys_self = 0.0
        y_loc_exp = 0.0
        y_grid_exp = 0.0
        y_demand = 0.0
        y_deliv_loc = 0.0
        y_deliv_ext = 0.0
        y_deliv_grid = 0.0
        y_ch_loss = 0.0
        y_dis_loss = 0.0
        y_loc_st_loss = 0.0

        y_tn_demand = {tn.tenant_id: 0.0 for tn in tenants}
        y_tn_loc = {tn.tenant_id: 0.0 for tn in tenants}
        y_tn_ext = {tn.tenant_id: 0.0 for tn in tenants}
        y_tn_grid = {tn.tenant_id: 0.0 for tn in tenants}

        for t in range(lo, hi):
            load_tot = sum(tenant_load_series[tn.tenant_id][t] for tn in tenants)
            g_loc = local_green_gen[t]
            c_loc = local_green_curt[t]
            g_ext = ext_green_in[t]
            x_grid = grid_export[t]
            e_ch_tot = sum(st.charge_kwh[t] for st in storages)
            e_dis_tot = sum(st.discharge_kwh[t] for st in storages)

            # 1. Direct campus load & storage charging source split (same across discharge rules)
            d_loc = min(g_loc, load_tot)
            rem_loc = max(0.0, g_loc - d_loc)
            ch_loc = min(rem_loc, e_ch_tot)
            loc_exp = max(0.0, rem_loc - ch_loc)

            rem_load1 = max(0.0, load_tot - d_loc)
            rem_ch1 = max(0.0, e_ch_tot - ch_loc)
            d_ext = min(g_ext, rem_load1)
            ch_ext = min(max(0.0, g_ext - d_ext), rem_ch1)
            ch_grid = max(0.0, e_ch_tot - ch_loc - ch_ext)

            # 2. Per-storage cell inventory update & discharge source split
            dis_by_source = {"local_green": 0.0, "external_green": 0.0, "grid": 0.0}
            step_ch_loss = 0.0
            step_dis_loss = 0.0
            step_loc_st_loss = 0.0

            for b_idx, st in enumerate(storages):
                b_inv = inv[b_idx]
                b_ch = st.charge_kwh[t]
                b_dis = st.discharge_kwh[t]

                # Apply charging inflows
                if b_ch > _EPS and e_ch_tot > _EPS:
                    alpha = b_ch / e_ch_tot
                    b_ch_loc = alpha * ch_loc
                    b_ch_ext = alpha * ch_ext
                    b_ch_grid = alpha * ch_grid
                    b_inv["local_green"] += st.charge_efficiency * b_ch_loc
                    b_inv["external_green"] += st.charge_efficiency * b_ch_ext
                    b_inv["grid"] += st.charge_efficiency * b_ch_grid
                    loss_c = (1.0 - st.charge_efficiency) * b_ch
                    step_ch_loss += loss_c
                    step_loc_st_loss += (1.0 - st.charge_efficiency) * b_ch_loc

                # Apply discharging outflows
                if b_dis > _EPS:
                    cell_need = b_dis / st.discharge_efficiency
                    avail_tot = b_inv["local_green"] + b_inv["external_green"] + b_inv["grid"]
                    loss_d = cell_need - b_dis
                    step_dis_loss += loss_d

                    if avail_tot <= _EPS:
                        # Defensive fallback if solution discharges when modeled cell is empty
                        dis_by_source["grid"] += b_dis
                    elif rule == "pro_rata":
                        depl_loc = min(b_inv["local_green"], cell_need * (b_inv["local_green"] / avail_tot))
                        depl_ext = min(
                            b_inv["external_green"], cell_need * (b_inv["external_green"] / avail_tot)
                        )
                        depl_grid = min(b_inv["grid"], max(0.0, cell_need - depl_loc - depl_ext))
                        b_inv["local_green"] = max(0.0, b_inv["local_green"] - depl_loc)
                        b_inv["external_green"] = max(0.0, b_inv["external_green"] - depl_ext)
                        b_inv["grid"] = max(0.0, b_inv["grid"] - depl_grid)
                        ac_loc = st.discharge_efficiency * depl_loc
                        ac_ext = st.discharge_efficiency * depl_ext
                        ac_grid = max(0.0, b_dis - ac_loc - ac_ext)
                        dis_by_source["local_green"] += ac_loc
                        dis_by_source["external_green"] += ac_ext
                        dis_by_source["grid"] += ac_grid
                        step_loc_st_loss += depl_loc - ac_loc
                    elif rule == "green_priority":
                        depl_loc = min(cell_need, b_inv["local_green"])
                        rem_need = max(0.0, cell_need - depl_loc)
                        depl_ext = min(rem_need, b_inv["external_green"])
                        rem_need2 = max(0.0, rem_need - depl_ext)
                        depl_grid = min(rem_need2, b_inv["grid"])
                        b_inv["local_green"] = max(0.0, b_inv["local_green"] - depl_loc)
                        b_inv["external_green"] = max(0.0, b_inv["external_green"] - depl_ext)
                        b_inv["grid"] = max(0.0, b_inv["grid"] - depl_grid)
                        ac_loc = st.discharge_efficiency * depl_loc
                        ac_ext = st.discharge_efficiency * depl_ext
                        ac_grid = max(0.0, b_dis - ac_loc - ac_ext)
                        dis_by_source["local_green"] += ac_loc
                        dis_by_source["external_green"] += ac_ext
                        dis_by_source["grid"] += ac_grid
                        step_loc_st_loss += depl_loc - ac_loc
                    else:
                        raise ValueError(f"Unsupported discharge rule: {rule!r}")

            # 3. Portion of storage discharge serving campus load vs re-export
            rem_load_after_dir = max(0.0, load_tot - d_loc - d_ext)
            if e_dis_tot > _EPS and rem_load_after_dir < e_dis_tot:
                beta_load = rem_load_after_dir / e_dis_tot
            else:
                beta_load = 1.0

            deliv_loc = d_loc + beta_load * dis_by_source["local_green"]
            deliv_ext = d_ext + beta_load * dis_by_source["external_green"]
            deliv_grid = max(0.0, load_tot - deliv_loc - deliv_ext)

            # 4. Document 688 per-step consumption-share attribution to tenants
            if load_tot > _EPS:
                for tn in tenants:
                    tid = tn.tenant_id
                    lu = tenant_load_series[tid][t]
                    share = lu / load_tot
                    y_tn_demand[tid] += lu
                    y_tn_loc[tid] += share * deliv_loc
                    y_tn_ext[tid] += share * deliv_ext
                    y_tn_grid[tid] += share * deliv_grid

            y_avail_loc += g_loc + c_loc
            y_act_loc += g_loc
            y_curt += c_loc
            y_phys_self += d_loc + ch_loc
            y_loc_exp += loc_exp
            y_grid_exp += x_grid
            y_demand += load_tot
            y_deliv_loc += deliv_loc
            y_deliv_ext += deliv_ext
            y_deliv_grid += deliv_grid
            y_ch_loss += step_ch_loss
            y_dis_loss += step_dis_loss
            y_loc_st_loss += step_loc_st_loss

        soc_end = {s: sum(b_inv[s] for b_inv in inv) for s in _SOURCE_KEYS}
        carryover_delta = {s: soc_end[s] - soc_start[s] for s in _SOURCE_KEYS}

        self_cons_pct = (y_phys_self / y_avail_loc * 100.0) if y_avail_loc > _EPS else None
        deliv_share_pct = (y_deliv_loc / y_demand * 100.0) if y_demand > _EPS else None
        export_share_pct = (y_grid_exp / y_avail_loc * 100.0) if y_avail_loc > _EPS else None

        for tn in tenants:
            tid = tn.tenant_id
            tenant_totals[tid]["demand_kwh"] += y_tn_demand[tid]
            tenant_totals[tid]["delivered_local_green_kwh"] += y_tn_loc[tid]
            tenant_totals[tid]["delivered_external_green_kwh"] += y_tn_ext[tid]
            tenant_totals[tid]["delivered_grid_kwh"] += y_tn_grid[tid]

        annual_records.append(
            AnnualAuditRecord(
                year_index=year_idx,
                start_step=lo,
                end_step=hi,
                available_local_green_kwh=y_avail_loc,
                actual_local_green_kwh=y_act_loc,
                curtailment_kwh=y_curt,
                physical_self_consumed_kwh=y_phys_self,
                local_green_export_kwh=y_loc_exp,
                grid_export_kwh=y_grid_exp,
                total_tenant_demand_kwh=y_demand,
                delivered_local_green_kwh=y_deliv_loc,
                delivered_external_green_kwh=y_deliv_ext,
                delivered_grid_kwh=y_deliv_grid,
                storage_charge_loss_kwh=y_ch_loss,
                storage_discharge_loss_kwh=y_dis_loss,
                storage_round_trip_loss_kwh=y_ch_loss + y_dis_loss,
                local_green_storage_loss_kwh=y_loc_st_loss,
                soc_start=soc_start,
                soc_end=soc_end,
                carryover_delta=carryover_delta,
                tenant_demand_kwh=y_tn_demand,
                tenant_delivered_local_green_kwh=y_tn_loc,
                tenant_delivered_external_green_kwh=y_tn_ext,
                tenant_delivered_grid_kwh=y_tn_grid,
                self_consumption_rate_pct=self_cons_pct,
                delivered_green_share_pct=deliv_share_pct,
                grid_export_share_pct=export_share_pct,
            )
        )

    final_soc_by_source = {s: sum(b_inv[s] for b_inv in inv) for s in _SOURCE_KEYS}
    total_carryover_delta = {
        s: final_soc_by_source[s] - initial_soc_by_source[s] for s in _SOURCE_KEYS
    }

    return SimulationResult(
        rule=rule,
        annual=annual_records,
        total_available_local_green_kwh=sum(r.available_local_green_kwh for r in annual_records),
        total_actual_local_green_kwh=sum(r.actual_local_green_kwh for r in annual_records),
        total_curtailment_kwh=sum(r.curtailment_kwh for r in annual_records),
        total_physical_self_consumed_kwh=sum(r.physical_self_consumed_kwh for r in annual_records),
        total_local_green_export_kwh=sum(r.local_green_export_kwh for r in annual_records),
        total_grid_export_kwh=sum(r.grid_export_kwh for r in annual_records),
        total_tenant_demand_kwh=sum(r.total_tenant_demand_kwh for r in annual_records),
        total_delivered_local_green_kwh=sum(r.delivered_local_green_kwh for r in annual_records),
        total_delivered_external_green_kwh=sum(
            r.delivered_external_green_kwh for r in annual_records
        ),
        total_delivered_grid_kwh=sum(r.delivered_grid_kwh for r in annual_records),
        total_storage_charge_loss_kwh=sum(r.storage_charge_loss_kwh for r in annual_records),
        total_storage_discharge_loss_kwh=sum(r.storage_discharge_loss_kwh for r in annual_records),
        total_storage_round_trip_loss_kwh=sum(
            r.storage_round_trip_loss_kwh for r in annual_records
        ),
        total_local_green_storage_loss_kwh=sum(
            r.local_green_storage_loss_kwh for r in annual_records
        ),
        initial_soc_by_source=initial_soc_by_source,
        final_soc_by_source=final_soc_by_source,
        total_carryover_delta=total_carryover_delta,
        tenant_totals=tenant_totals,
    )


def _r6(val: float | None) -> float | None:
    return round(val, 6) if val is not None else None


def _r2(val: float) -> float:
    res = round(val, 2)
    return 0.0 if res == 0.0 else res


def _build_infeasible_report(currency: str) -> dict[str, Any]:
    return {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": {
            "zh-CN": "多户账单与绿电归属评价报告",
            "en-US": "Multi-Tenant Billing & Green Attribution Report",
        },
        "evaluator": PLUGIN_REF,
        "summary": {
            "zh-CN": "核心优化求解未获得可行解，多户账单与绿电归属复核跳过，全部量化指标如实输出 null。",
            "en-US": (
                "Core optimization produced no feasible solution; multi-tenant billing and "
                "green attribution audit skipped with all numeric KPIs reported as null."
            ),
        },
        "metrics": [
            {
                "id": "audit_compliance_status",
                "label": {"zh-CN": "逐年结转合规复核结论", "en-US": "Annual Carryover Audit Status"},
                "value": "INFEASIBLE",
                "unit": "1",
            },
            {
                "id": "failed_years_count",
                "label": {"zh-CN": "未达标运营年数", "en-US": "Failed Operation Years Count"},
                "value": None,
                "unit": "1",
            },
            {
                "id": "total_local_green_self_consumed_kwh",
                "label": {"zh-CN": "项目物理自发自用绿电量", "en-US": "Physical Self-Consumed Local Green"},
                "value": None,
                "unit": "kWh",
            },
            {
                "id": "total_delivered_local_green_kwh",
                "label": {"zh-CN": "到户交付本地绿电量（选定规则）", "en-US": "Delivered Local Green (Selected Rule)"},
                "value": None,
                "unit": "kWh",
            },
            {
                "id": "total_delivered_local_green_alt_rule_kwh",
                "label": {"zh-CN": "到户交付本地绿电量（对照规则）", "en-US": "Delivered Local Green (Alternate Rule)"},
                "value": None,
                "unit": "kWh",
            },
            {
                "id": "total_storage_round_trip_loss_kwh",
                "label": {"zh-CN": "共享储能往返损耗电量", "en-US": "Shared Storage Round-Trip Loss"},
                "value": None,
                "unit": "kWh",
            },
            {
                "id": "final_local_green_carryover_kwh",
                "label": {"zh-CN": "期末本地绿电库存结转量", "en-US": "End-of-Horizon Local Green Carryover"},
                "value": None,
                "unit": "kWh",
            },
            {
                "id": "total_tenant_demand_kwh",
                "label": {"zh-CN": "园区租户总用电量", "en-US": "Total Tenant Electricity Demand"},
                "value": None,
                "unit": "kWh",
            },
            {
                "id": "overall_delivered_green_share_pct",
                "label": {"zh-CN": "全期到户本地绿电占比", "en-US": "Overall Delivered Local Green Share"},
                "value": None,
                "unit": "%",
            },
            {
                "id": "overall_self_consumption_rate_pct",
                "label": {"zh-CN": "全期物理自发自用率", "en-US": "Overall Physical Self-Consumption Rate"},
                "value": None,
                "unit": "%",
            },
            {
                "id": "total_tenant_bills",
                "label": {"zh-CN": "园区租户账单总额", "en-US": "Total Tenant Bills"},
                "value": None,
                "unit": currency,
            },
            {
                "id": "consolidated_internal_settlement_net",
                "label": {"zh-CN": "园区合并口径内部结算净差额", "en-US": "Park-Consolidated Internal Settlement Net"},
                "value": None,
                "unit": currency,
            },
        ],
        "charts": [],
        "tables": [],
        "extensions": {
            "ies.multi_tenant_ledger": {
                "audit_status": "INFEASIBLE",
                "compliance_passed": None,
                "failed_years": [],
                "violations": [],
            }
        },
    }


def evaluate(work_in: Path, work_out: Path) -> None:
    """Execute deterministic multi-tenant billing and green-power carryover audit."""
    solution = _read_json(work_in / "solution.json")
    if not isinstance(solution, Mapping):
        raise TypeError("evaluator /work/in/solution.json must be a JSON object")

    request, params = _load_request_and_parameters(work_in)

    finance_doc = request.get("finance") if isinstance(request.get("finance"), Mapping) else {}
    raw_currency = params.get("currency")
    currency = (
        str(raw_currency).strip()
        if isinstance(raw_currency, str) and raw_currency.strip()
        else str(finance_doc.get("currency") or "CNY")
    )

    solver_summary = solution.get("solver_summary")
    if not isinstance(solver_summary, Mapping) or not bool(
        solver_summary.get("has_feasible_solution", False)
    ):
        work_out.mkdir(parents=True, exist_ok=True)
        (work_out / "evaluation_report.json").write_text(
            json.dumps(_build_infeasible_report(currency), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return

    discharge_rule = str(params.get("discharge_rule") or "pro_rata")
    if discharge_rule not in ("pro_rata", "green_priority"):
        raise ValueError(
            f"Parameter 'discharge_rule' must be 'pro_rata' or 'green_priority': {discharge_rule!r}"
        )
    alt_rule = "green_priority" if discharge_rule == "pro_rata" else "pro_rata"

    min_annual_deliv_kwh = _optional_float_param(
        params.get("min_annual_delivered_green_kwh"),
        name="min_annual_delivered_green_kwh",
        min_val=0.0,
    )
    min_annual_share_pct = _optional_float_param(
        params.get("min_annual_green_demand_share_pct"),
        name="min_annual_green_demand_share_pct",
        min_val=0.0,
        max_val=100.0,
    )
    min_annual_self_pct = _optional_float_param(
        params.get("min_annual_self_consumption_rate_pct"),
        name="min_annual_self_consumption_rate_pct",
        min_val=0.0,
        max_val=100.0,
    )
    max_annual_exp_pct = _optional_float_param(
        params.get("max_annual_grid_export_share_pct"),
        name="max_annual_grid_export_share_pct",
        min_val=0.0,
        max_val=100.0,
    )

    default_green_tariff = _float_param(
        params.get("default_green_tariff_per_kwh"),
        name="default_green_tariff_per_kwh",
        default=0.6,
        min_val=0.0,
    )
    raw_ext_tariff = _optional_float_param(
        params.get("default_external_green_tariff_per_kwh"),
        name="default_external_green_tariff_per_kwh",
        min_val=0.0,
    )
    default_ext_green_tariff = (
        raw_ext_tariff if raw_ext_tariff is not None else default_green_tariff
    )
    default_grid_tariff = _float_param(
        params.get("default_grid_tariff_per_kwh"),
        name="default_grid_tariff_per_kwh",
        default=0.8,
        min_val=0.0,
    )

    load_var_ids = _str_list(params.get("load_variable_ids"), ("electricity_in",))
    gen_var_ids = _str_list(params.get("generation_variable_ids"), ("electric_out",))
    curt_var_ids = _str_list(params.get("curtailment_variable_ids"), ("curtailment",))
    grid_imp_var_ids = _str_list(params.get("grid_import_variable_ids"), ("electricity_import",))
    grid_exp_var_ids = _str_list(params.get("grid_export_variable_ids"), ("electricity_export",))
    st_ch_var_ids = _str_list(params.get("storage_charge_variable_ids"), ("charge_in", "charge"))
    st_dis_var_ids = _str_list(
        params.get("storage_discharge_variable_ids"), ("discharge_out", "discharge")
    )
    st_eng_var_ids = _str_list(params.get("storage_energy_variable_ids"), ("stored_energy",))

    artifact_doc = _parse_artifact_doc(request)
    artifact_devices: Mapping[str, Any] = (
        artifact_doc.get("devices") if isinstance(artifact_doc.get("devices"), Mapping) else {}
    )
    planning_doc = (
        artifact_doc.get("planning") if isinstance(artifact_doc.get("planning"), Mapping) else {}
    )
    planning_vars_doc: Mapping[str, Any] = (
        planning_doc.get("variables") if isinstance(planning_doc.get("variables"), Mapping) else {}
    )
    device_models: Mapping[str, Any] = (
        request.get("device_models") if isinstance(request.get("device_models"), Mapping) else {}
    )
    time_axis = request.get("time_axis") if isinstance(request.get("time_axis"), Mapping) else {}
    step_hours = float(time_axis.get("step_hours", 1.0))
    unit_conversions: Mapping[str, Any] = (
        request.get("unit_conversions")
        if isinstance(request.get("unit_conversions"), Mapping)
        else {}
    )

    solved_pvars, built_by_instance, scales_by_instance = _extract_solution_scalings(solution)
    series_by_key, step_count = _index_solution_series(solution)
    if step_count <= 0:
        raise ValueError("solution.json contains no time-series entries")

    annual_bounds = _resolve_annual_boundaries(time_axis, step_count)
    num_years = len(annual_bounds)

    # Resolve tenants
    raw_tenants = params.get("tenants")
    tenants: list[TenantSpec] = []
    if isinstance(raw_tenants, list) and raw_tenants:
        seen_tids: set[str] = set()
        for entry in raw_tenants:
            if not isinstance(entry, Mapping):
                raise ValueError(f"Tenant entry must be an object: {entry!r}")
            tid = entry.get("tenant_id")
            if not isinstance(tid, str) or not tid.strip():
                raise ValueError(f"Tenant entry missing valid tenant_id: {entry!r}")
            if tid in seen_tids:
                raise ValueError(f"Duplicate tenant_id: {tid!r}")
            seen_tids.add(tid)
            tname = str(entry.get("name") or tid)
            ldevs = tuple(_device_ref_list(entry.get("load_devices")))
            if not ldevs:
                raise ValueError(f"Tenant {tid!r} must specify at least one load device")
            gt = _optional_float_param(
                entry.get("green_tariff_per_kwh"),
                name=f"tenants[{tid}].green_tariff_per_kwh",
                min_val=0.0,
            )
            egt = _optional_float_param(
                entry.get("external_green_tariff_per_kwh"),
                name=f"tenants[{tid}].external_green_tariff_per_kwh",
                min_val=0.0,
            )
            grt = _optional_float_param(
                entry.get("grid_tariff_per_kwh"),
                name=f"tenants[{tid}].grid_tariff_per_kwh",
                min_val=0.0,
            )
            ff = _float_param(
                entry.get("fixed_annual_fee"),
                name=f"tenants[{tid}].fixed_annual_fee",
                default=0.0,
                min_val=0.0,
            )
            tenants.append(
                TenantSpec(
                    tenant_id=tid,
                    name=tname,
                    load_devices=ldevs,
                    green_tariff=gt if gt is not None else default_green_tariff,
                    external_green_tariff=(
                        egt
                        if egt is not None
                        else (gt if gt is not None else default_ext_green_tariff)
                    ),
                    grid_tariff=grt if grt is not None else default_grid_tariff,
                    fixed_annual_fee=ff,
                )
            )
    else:
        for inst in sorted(artifact_devices):
            dev = artifact_devices[inst]
            if not isinstance(dev, Mapping):
                continue
            if dev.get("category") == "load" and _has_electric_interface(
                dev, device_models.get(inst), ("in",)
            ):
                if not built_by_instance.get(inst, True):
                    continue
                tenants.append(
                    TenantSpec(
                        tenant_id=inst,
                        name=inst,
                        load_devices=(inst,),
                        green_tariff=default_green_tariff,
                        external_green_tariff=default_ext_green_tariff,
                        grid_tariff=default_grid_tariff,
                        fixed_annual_fee=0.0,
                    )
                )

    # Resolve tenant load series (fail-fast if any built tenant load device is unmatched)
    tenant_load_series: dict[str, list[float]] = {}
    for tn in tenants:
        tenant_load_series[tn.tenant_id] = _sum_device_series_kwh(
            tn.load_devices,
            load_var_ids,
            series_by_key,
            step_count,
            step_hours,
            unit_conversions,
            require_each_built=True,
            built_by_instance=built_by_instance,
            label=f"tenant {tn.tenant_id!r} load",
        )

    # Resolve local green, external green, grid, and storage devices
    explicit_local_green = _device_ref_list(params.get("local_green_devices"))
    if explicit_local_green:
        local_green_ids = explicit_local_green
    else:
        local_green_ids = [
            inst
            for inst in sorted(artifact_devices)
            if isinstance(artifact_devices[inst], Mapping)
            and _is_renewable_device(artifact_devices[inst])
        ]

    ext_green_ids = _device_ref_list(params.get("external_green_devices"))
    ext_green_set = set(ext_green_ids)

    explicit_grid = _device_ref_list(params.get("grid_devices"))
    if explicit_grid:
        grid_ids = explicit_grid
    else:
        grid_ids = [
            inst
            for inst in sorted(artifact_devices)
            if inst not in ext_green_set
            and isinstance(artifact_devices[inst], Mapping)
            and artifact_devices[inst].get("category") == "boundary"
            and _has_electric_interface(artifact_devices[inst], device_models.get(inst))
        ]

    explicit_storage = _device_ref_list(params.get("storage_devices"))
    if explicit_storage:
        storage_ids = explicit_storage
    else:
        storage_ids = [
            inst
            for inst in sorted(artifact_devices)
            if isinstance(artifact_devices[inst], Mapping)
            and artifact_devices[inst].get("category") == "storage"
            and _has_electric_interface(artifact_devices[inst], device_models.get(inst))
        ]

    local_green_gen = _sum_device_series_kwh(
        local_green_ids,
        gen_var_ids,
        series_by_key,
        step_count,
        step_hours,
        unit_conversions,
        built_by_instance=built_by_instance,
    )
    local_green_curt = _sum_device_series_kwh(
        local_green_ids,
        curt_var_ids,
        series_by_key,
        step_count,
        step_hours,
        unit_conversions,
        built_by_instance=built_by_instance,
    )
    ext_green_in = _sum_device_series_kwh(
        ext_green_ids,
        (*grid_imp_var_ids, *gen_var_ids),
        series_by_key,
        step_count,
        step_hours,
        unit_conversions,
        built_by_instance=built_by_instance,
    )
    grid_export = _sum_device_series_kwh(
        grid_ids,
        grid_exp_var_ids,
        series_by_key,
        step_count,
        step_hours,
        unit_conversions,
        built_by_instance=built_by_instance,
    )

    storages = _resolve_storage_specs(
        storage_ids,
        artifact_devices,
        planning_vars_doc,
        solved_pvars,
        built_by_instance,
        scales_by_instance,
        series_by_key,
        st_ch_var_ids,
        st_dis_var_ids,
        st_eng_var_ids,
        step_count,
        step_hours,
        unit_conversions,
    )

    # Optional solver linear source-split extraction from solution.system_series
    raw_solver_split = params.get("solver_source_split")
    solver_split_cfg = raw_solver_split if isinstance(raw_solver_split, Mapping) else {}
    system_series = (
        solution.get("system_series") if isinstance(solution.get("system_series"), Mapping) else {}
    )
    solver_direct_series: list[float] | None = None
    solver_dis_series: list[float] | None = None
    solver_ch_series: list[float] | None = None
    solver_soc_series: list[float] | None = None

    direct_key = solver_split_cfg.get("direct_green_series")
    if isinstance(direct_key, str) and direct_key:
        entry = _resolve_system_series_entry(direct_key, system_series)
        solver_direct_series = _convert_series_to_kwh(
            entry["values"], str(entry.get("unit") or "kW"), step_hours, unit_conversions
        )
    dis_key = solver_split_cfg.get("storage_green_discharge_series")
    if isinstance(dis_key, str) and dis_key:
        entry = _resolve_system_series_entry(dis_key, system_series)
        solver_dis_series = _convert_series_to_kwh(
            entry["values"], str(entry.get("unit") or "kW"), step_hours, unit_conversions
        )
    ch_key = solver_split_cfg.get("storage_green_charge_series")
    if isinstance(ch_key, str) and ch_key:
        entry = _resolve_system_series_entry(ch_key, system_series)
        solver_ch_series = _convert_series_to_kwh(
            entry["values"], str(entry.get("unit") or "kW"), step_hours, unit_conversions
        )
    soc_key = solver_split_cfg.get("storage_green_soc_series")
    if isinstance(soc_key, str) and soc_key:
        entry = _resolve_system_series_entry(soc_key, system_series)
        solver_soc_series = _convert_series_to_kwh(
            entry["values"], str(entry.get("unit") or "kWh"), step_hours, unit_conversions
        )

    has_solver_deliv = solver_direct_series is not None or solver_dis_series is not None
    solver_annual_deliv: list[float | None] = []
    solver_annual_charge: list[float | None] = []
    solver_annual_soc_end: list[float | None] = []
    for _, lo, hi in annual_bounds:
        if has_solver_deliv:
            val = 0.0
            if solver_direct_series is not None:
                val += sum(max(0.0, solver_direct_series[t]) for t in range(lo, hi))
            if solver_dis_series is not None:
                val += sum(max(0.0, solver_dis_series[t]) for t in range(lo, hi))
            solver_annual_deliv.append(val)
        else:
            solver_annual_deliv.append(None)
        if solver_ch_series is not None:
            solver_annual_charge.append(sum(max(0.0, solver_ch_series[t]) for t in range(lo, hi)))
        else:
            solver_annual_charge.append(None)
        if solver_soc_series is not None and hi > lo:
            solver_annual_soc_end.append(solver_soc_series[hi - 1])
        else:
            solver_annual_soc_end.append(None)

    # Execute both deterministic carryover rules
    sim_pro_rata = _run_carryover_simulation(
        rule="pro_rata",
        step_count=step_count,
        annual_bounds=annual_bounds,
        tenants=tenants,
        tenant_load_series=tenant_load_series,
        local_green_gen=local_green_gen,
        local_green_curt=local_green_curt,
        ext_green_in=ext_green_in,
        grid_export=grid_export,
        storages=storages,
    )
    sim_green_prio = _run_carryover_simulation(
        rule="green_priority",
        step_count=step_count,
        annual_bounds=annual_bounds,
        tenants=tenants,
        tenant_load_series=tenant_load_series,
        local_green_gen=local_green_gen,
        local_green_curt=local_green_curt,
        ext_green_in=ext_green_in,
        grid_export=grid_export,
        storages=storages,
    )

    primary_sim = sim_pro_rata if discharge_rule == "pro_rata" else sim_green_prio
    alt_sim = sim_green_prio if discharge_rule == "pro_rata" else sim_pro_rata

    # Strict annual compliance audit on primary_sim
    has_any_threshold = any(
        x is not None
        for x in (
            min_annual_deliv_kwh,
            min_annual_share_pct,
            min_annual_self_pct,
            max_annual_exp_pct,
        )
    )
    year_audit_verdicts: list[str] = []
    year_audit_notes: list[dict[str, str]] = []
    failed_years: list[int] = []
    all_violations: list[dict[str, Any]] = []

    for rec in primary_sim.annual:
        if not has_any_threshold:
            year_audit_verdicts.append("NOT_CONFIGURED")
            year_audit_notes.append({"zh-CN": "未配置年度红线阈值", "en-US": "No annual thresholds configured"})
            continue

        y_viols_zh: list[str] = []
        y_viols_en: list[str] = []

        if min_annual_deliv_kwh is not None:
            if rec.delivered_local_green_kwh + _CMP_TOL < min_annual_deliv_kwh:
                y_viols_zh.append(
                    f"到户绿电 {round(rec.delivered_local_green_kwh, 3)} kWh < 目标 {min_annual_deliv_kwh} kWh"
                )
                y_viols_en.append(
                    f"delivered local green {round(rec.delivered_local_green_kwh, 3)} kWh < target {min_annual_deliv_kwh} kWh"
                )
                all_violations.append(
                    {
                        "operation_year": rec.year_index,
                        "criterion": "min_annual_delivered_green_kwh",
                        "actual": _r6(rec.delivered_local_green_kwh),
                        "threshold": min_annual_deliv_kwh,
                    }
                )

        if min_annual_share_pct is not None:
            actual_share = rec.delivered_green_share_pct
            if actual_share is None or actual_share + _CMP_TOL < min_annual_share_pct:
                actual_str = "null" if actual_share is None else f"{round(actual_share, 2)}%"
                y_viols_zh.append(f"到户绿电占比 {actual_str} < 目标 {min_annual_share_pct}%")
                y_viols_en.append(f"delivered green share {actual_str} < target {min_annual_share_pct}%")
                all_violations.append(
                    {
                        "operation_year": rec.year_index,
                        "criterion": "min_annual_green_demand_share_pct",
                        "actual": _r6(actual_share),
                        "threshold": min_annual_share_pct,
                    }
                )

        if min_annual_self_pct is not None:
            actual_self = rec.self_consumption_rate_pct
            if actual_self is None or actual_self + _CMP_TOL < min_annual_self_pct:
                actual_str = "null" if actual_self is None else f"{round(actual_self, 2)}%"
                y_viols_zh.append(f"物理自发自用率 {actual_str} < 目标 {min_annual_self_pct}%")
                y_viols_en.append(
                    f"physical self-consumption rate {actual_str} < target {min_annual_self_pct}%"
                )
                all_violations.append(
                    {
                        "operation_year": rec.year_index,
                        "criterion": "min_annual_self_consumption_rate_pct",
                        "actual": _r6(actual_self),
                        "threshold": min_annual_self_pct,
                    }
                )

        if max_annual_exp_pct is not None:
            actual_exp = rec.grid_export_share_pct
            if actual_exp is not None and actual_exp - _CMP_TOL > max_annual_exp_pct:
                y_viols_zh.append(
                    f"上网占比 {round(actual_exp, 2)}% > 上限 {max_annual_exp_pct}%"
                )
                y_viols_en.append(
                    f"grid export share {round(actual_exp, 2)}% > ceiling {max_annual_exp_pct}%"
                )
                all_violations.append(
                    {
                        "operation_year": rec.year_index,
                        "criterion": "max_annual_grid_export_share_pct",
                        "actual": _r6(actual_exp),
                        "threshold": max_annual_exp_pct,
                    }
                )

        if y_viols_zh:
            failed_years.append(rec.year_index)
            year_audit_verdicts.append("🔴 FAIL")
            year_audit_notes.append(
                {
                    "zh-CN": "🔴 未通过：" + "；".join(y_viols_zh),
                    "en-US": "🔴 FAILED: " + "; ".join(y_viols_en),
                }
            )
        else:
            year_audit_verdicts.append("PASS")
            year_audit_notes.append(
                {"zh-CN": "通过（全部年度红线达标）", "en-US": "Passed all annual thresholds"}
            )

    if not has_any_threshold:
        overall_status = "NOT_CONFIGURED"
        compliance_passed: bool | None = None
    elif failed_years:
        overall_status = "FAIL"
        compliance_passed = False
    else:
        overall_status = "PASS"
        compliance_passed = True

    # Per-tenant billing & park-consolidated zero-offset internal settlement
    tenant_bill_rows: list[list[Any]] = []
    settlement_rows: list[list[Any]] = []
    op_loc_total = 0.0
    op_ext_total = 0.0
    op_grid_total = 0.0
    op_fixed_total = 0.0
    tenant_bills_ext: list[dict[str, Any]] = []

    for tn in tenants:
        tid = tn.tenant_id
        tt = primary_sim.tenant_totals[tid]
        dem = tt["demand_kwh"]
        loc = tt["delivered_local_green_kwh"]
        ext = tt["delivered_external_green_kwh"]
        grd = tt["delivered_grid_kwh"]
        g_share = (loc / dem * 100.0) if dem > _EPS else None

        b_loc = _r2(loc * tn.green_tariff)
        b_ext = _r2(ext * tn.external_green_tariff)
        b_grd = _r2(grd * tn.grid_tariff)
        b_fix = _r2(tn.fixed_annual_fee * num_years)
        b_tot = _r2(b_loc + b_ext + b_grd + b_fix)
        avg_price = round(b_tot / dem, 6) if dem > _EPS else None

        op_loc_total = _r2(op_loc_total + b_loc)
        op_ext_total = _r2(op_ext_total + b_ext)
        op_grid_total = _r2(op_grid_total + b_grd)
        op_fixed_total = _r2(op_fixed_total + b_fix)

        tenant_bill_rows.append(
            [
                tid,
                tn.name,
                _r6(dem),
                _r6(loc),
                _r6(ext),
                _r6(grd),
                _r6(g_share),
                b_loc,
                b_ext,
                b_grd,
                b_fix,
                b_tot,
                avg_price,
            ]
        )
        tenant_bills_ext.append(
            {
                "tenant_id": tid,
                "name": tn.name,
                "demand_kwh": _r6(dem),
                "delivered_local_green_kwh": _r6(loc),
                "delivered_external_green_kwh": _r6(ext),
                "delivered_grid_kwh": _r6(grd),
                "delivered_green_share_pct": _r6(g_share),
                "local_green_charge": b_loc,
                "external_green_charge": b_ext,
                "grid_charge": b_grd,
                "fixed_fee": b_fix,
                "total_bill": b_tot,
                "avg_unit_price": avg_price,
            }
        )

    op_grand_total = _r2(op_loc_total + op_ext_total + op_grid_total + op_fixed_total)
    overall_deliv_share_pct = (
        primary_sim.total_delivered_local_green_kwh / primary_sim.total_tenant_demand_kwh * 100.0
        if primary_sim.total_tenant_demand_kwh > _EPS
        else None
    )
    overall_self_cons_pct = (
        primary_sim.total_physical_self_consumed_kwh
        / primary_sim.total_available_local_green_kwh
        * 100.0
        if primary_sim.total_available_local_green_kwh > _EPS
        else None
    )
    overall_avg_price = (
        round(op_grand_total / primary_sim.total_tenant_demand_kwh, 6)
        if primary_sim.total_tenant_demand_kwh > _EPS
        else None
    )

    tenant_bill_rows.append(
        [
            "PARK_TOTAL",
            {"zh-CN": "园区租户合计", "en-US": "Park Tenant Total"},
            _r6(primary_sim.total_tenant_demand_kwh),
            _r6(primary_sim.total_delivered_local_green_kwh),
            _r6(primary_sim.total_delivered_external_green_kwh),
            _r6(primary_sim.total_delivered_grid_kwh),
            _r6(overall_deliv_share_pct),
            op_loc_total,
            op_ext_total,
            op_grid_total,
            op_fixed_total,
            op_grand_total,
            overall_avg_price,
        ]
    )

    # Park-consolidated zero-offset internal settlement table
    settlement_rows.append(
        [
            "park_operator",
            {"zh-CN": "园区能源运营方（内部应收）", "en-US": "Park Energy Operator (Receivable)"},
            op_loc_total,
            op_ext_total,
            op_grid_total,
            op_fixed_total,
            op_grand_total,
        ]
    )
    for tb in tenant_bills_ext:
        settlement_rows.append(
            [
                tb["tenant_id"],
                {"zh-CN": f"租户 {tb['name']}（内部应付）", "en-US": f"Tenant {tb['name']} (Payable)"},
                _r2(-tb["local_green_charge"]),
                _r2(-tb["external_green_charge"]),
                _r2(-tb["grid_charge"]),
                _r2(-tb["fixed_fee"]),
                _r2(-tb["total_bill"]),
            ]
        )
    consolidated_net = _r2(op_grand_total - sum(tb["total_bill"] for tb in tenant_bills_ext))
    settlement_rows.append(
        [
            "CONSOLIDATED_NET",
            {"zh-CN": "园区合并口径抵销净额（恒为 0）", "en-US": "Park Consolidated Net (Zero-Offset)"},
            _r2(op_loc_total - sum(tb["local_green_charge"] for tb in tenant_bills_ext)),
            _r2(op_ext_total - sum(tb["external_green_charge"] for tb in tenant_bills_ext)),
            _r2(op_grid_total - sum(tb["grid_charge"] for tb in tenant_bills_ext)),
            _r2(op_fixed_total - sum(tb["fixed_fee"] for tb in tenant_bills_ext)),
            consolidated_net,
        ]
    )

    # Annual carryover reconciliation table
    annual_table_rows: list[list[Any]] = []
    for idx, rec in enumerate(primary_sim.annual):
        alt_rec = alt_sim.annual[idx]
        annual_table_rows.append(
            [
                rec.year_index,
                _r6(rec.available_local_green_kwh),
                _r6(rec.physical_self_consumed_kwh),
                _r6(rec.delivered_local_green_kwh),
                _r6(alt_rec.delivered_local_green_kwh),
                _r6(solver_annual_deliv[idx]),
                _r6(rec.storage_round_trip_loss_kwh),
                _r6(rec.local_green_storage_loss_kwh),
                _r6(rec.soc_start["local_green"]),
                _r6(rec.soc_end["local_green"]),
                _r6(rec.carryover_delta["local_green"]),
                _r6(rec.carryover_delta["grid"]),
                _r6(rec.self_consumption_rate_pct),
                _r6(rec.delivered_green_share_pct),
                _r6(rec.grid_export_share_pct),
                year_audit_verdicts[idx],
                year_audit_notes[idx],
            ]
        )

    total_solver_deliv = (
        sum(v for v in solver_annual_deliv if v is not None) if has_solver_deliv else None
    )
    overall_export_share_pct = (
        primary_sim.total_grid_export_kwh / primary_sim.total_available_local_green_kwh * 100.0
        if primary_sim.total_available_local_green_kwh > _EPS
        else None
    )
    annual_table_rows.append(
        [
            {"zh-CN": "全期合计", "en-US": "Total"},
            _r6(primary_sim.total_available_local_green_kwh),
            _r6(primary_sim.total_physical_self_consumed_kwh),
            _r6(primary_sim.total_delivered_local_green_kwh),
            _r6(alt_sim.total_delivered_local_green_kwh),
            _r6(total_solver_deliv),
            _r6(primary_sim.total_storage_round_trip_loss_kwh),
            _r6(primary_sim.total_local_green_storage_loss_kwh),
            _r6(primary_sim.initial_soc_by_source["local_green"]),
            _r6(primary_sim.final_soc_by_source["local_green"]),
            _r6(primary_sim.total_carryover_delta["local_green"]),
            _r6(primary_sim.total_carryover_delta["grid"]),
            _r6(overall_self_cons_pct),
            _r6(overall_deliv_share_pct),
            _r6(overall_export_share_pct),
            "🔴 FAIL" if overall_status == "FAIL" else overall_status,
            (
                {
                    "zh-CN": f"🔴 当前方案在 {len(failed_years)} 个运营年未达标（第 {failed_years} 年）",
                    "en-US": f"🔴 Current plan FAILED in {len(failed_years)} year(s): {failed_years}",
                }
                if overall_status == "FAIL"
                else (
                    {"zh-CN": "全部运营年达标通过", "en-US": "All operation years passed"}
                    if overall_status == "PASS"
                    else {"zh-CN": "未配置年度红线阈值", "en-US": "No annual thresholds configured"}
                )
            ),
        ]
    )

    # Per-tenant annual breakdown table
    tenant_annual_rows: list[list[Any]] = []
    for idx, rec in enumerate(primary_sim.annual):
        alt_rec = alt_sim.annual[idx]
        for tn in tenants:
            tid = tn.tenant_id
            dem = rec.tenant_demand_kwh[tid]
            loc = rec.tenant_delivered_local_green_kwh[tid]
            alt_loc = alt_rec.tenant_delivered_local_green_kwh[tid]
            ext = rec.tenant_delivered_external_green_kwh[tid]
            grd = rec.tenant_delivered_grid_kwh[tid]
            g_share = (loc / dem * 100.0) if dem > _EPS else None
            y_bill = _r2(
                _r2(loc * tn.green_tariff)
                + _r2(ext * tn.external_green_tariff)
                + _r2(grd * tn.grid_tariff)
                + _r2(tn.fixed_annual_fee)
            )
            tenant_annual_rows.append(
                [
                    rec.year_index,
                    tid,
                    tn.name,
                    _r6(dem),
                    _r6(loc),
                    _r6(alt_loc),
                    _r6(ext),
                    _r6(grd),
                    _r6(g_share),
                    y_bill,
                ]
            )

    # Disclosure table
    rule_label_zh = (
        "Pro-rata 按步初库存占比同比例出库"
        if discharge_rule == "pro_rata"
        else "green_priority 绿电优先出库（单步最大可交付上限）"
    )
    rule_label_en = (
        "Pro-rata SOC proportional pooling"
        if discharge_rule == "pro_rata"
        else "green_priority (single-step max deliverable green)"
    )
    disclosure_rows: list[list[Any]] = [
        [
            {"zh-CN": "选定出库归属规则", "en-US": "Selected discharge rule"},
            {"zh-CN": rule_label_zh, "en-US": rule_label_en},
        ],
        [
            {"zh-CN": "期初储能荷电归属（零洗绿）", "en-US": "Initial storage charge attribution"},
            {
                "zh-CN": (
                    f"100% 归入普通非绿网电（期初网电库存 {round(primary_sim.initial_soc_by_source['grid'], 4)} kWh，"
                    "期初本地绿电与外购绿电库存严格为 0.0 kWh）"
                ),
                "en-US": (
                    f"100% non-green grid electricity (initial grid cell energy "
                    f"{round(primary_sim.initial_soc_by_source['grid'], 4)} kWh; "
                    "initial local and external green inventory strictly 0.0 kWh)"
                ),
            },
        ],
        [
            {"zh-CN": "对内分户绿电归属规则", "en-US": "Internal tenant attribution rule"},
            {
                "zh-CN": "按 688 号文每时间步各法人实际用电量占比 L_u[t] / Σ L_v[t] 确定性分配",
                "en-US": "Document 688 actual per-step consumption share L_u[t] / sum(L_v[t])",
            },
        ],
        [
            {"zh-CN": "逐年合规复核门槛", "en-US": "Configured annual audit thresholds"},
            {
                "zh-CN": (
                    f"到户绿电 ≥ {min_annual_deliv_kwh} kWh；到户占比 ≥ {min_annual_share_pct}%；"
                    f"自发自用率 ≥ {min_annual_self_pct}%；上网占比 ≤ {max_annual_exp_pct}%（None 表示未启用）"
                ),
                "en-US": (
                    f"delivered_green >= {min_annual_deliv_kwh} kWh; "
                    f"green_demand_share >= {min_annual_share_pct}%; "
                    f"self_consumption >= {min_annual_self_pct}%; "
                    f"grid_export_share <= {max_annual_exp_pct}% (None = disabled)"
                ),
            },
        ],
    ]

    # Build summary with prominent red warning when FAILED
    if overall_status == "FAIL":
        summary = {
            "zh-CN": (
                f"🔴 [未通过 / FAIL] 当前调度方案在选定出库规则（{discharge_rule}）连续结转复核下未通过："
                f"第 {failed_years} 运营年低于目标红线（绝不以线性分源可行解冒充达标；"
                "该判定仅说明当前方案未通过，不代表整个规划问题无解）。"
                f"全期物理自发自用 {round(primary_sim.total_physical_self_consumed_kwh, 3)} kWh，"
                f"到户交付本地绿电 {round(primary_sim.total_delivered_local_green_kwh, 3)} kWh"
                f"（对照 {alt_rule}：{round(alt_sim.total_delivered_local_green_kwh, 3)} kWh），"
                f"储能往返损耗 {round(primary_sim.total_storage_round_trip_loss_kwh, 3)} kWh，"
                f"园区合并内部结算净差额 {consolidated_net:.2f} {currency}。"
            ),
            "en-US": (
                f"🔴 [FAILED] Current plan FAILED annual continuous carryover audit under {discharge_rule} "
                f"in operation year(s) {failed_years} (never disguising a linear feasible source split as passing; "
                "this flags the current dispatch plan as failed rather than proving the planning problem infeasible). "
                f"Physical self-consumption: {round(primary_sim.total_physical_self_consumed_kwh, 3)} kWh; "
                f"delivered local green: {round(primary_sim.total_delivered_local_green_kwh, 3)} kWh "
                f"({alt_rule} comparison: {round(alt_sim.total_delivered_local_green_kwh, 3)} kWh); "
                f"storage round-trip loss: {round(primary_sim.total_storage_round_trip_loss_kwh, 3)} kWh; "
                f"park-consolidated internal settlement net: {consolidated_net:.2f} {currency}."
            ),
        }
    elif overall_status == "PASS":
        summary = {
            "zh-CN": (
                f"通过（PASS）：选定出库规则（{discharge_rule}）连续跨年结转复核全部 {num_years} 个运营年均达标。"
                f"全期物理自发自用 {round(primary_sim.total_physical_self_consumed_kwh, 3)} kWh，"
                f"到户交付本地绿电 {round(primary_sim.total_delivered_local_green_kwh, 3)} kWh"
                f"（对照 {alt_rule}：{round(alt_sim.total_delivered_local_green_kwh, 3)} kWh），"
                f"储能往返损耗 {round(primary_sim.total_storage_round_trip_loss_kwh, 3)} kWh，"
                f"园区合并内部结算净差额 {consolidated_net:.2f} {currency}。"
            ),
            "en-US": (
                f"PASS: All {num_years} operation year(s) passed continuous carryover audit under {discharge_rule}. "
                f"Physical self-consumption: {round(primary_sim.total_physical_self_consumed_kwh, 3)} kWh; "
                f"delivered local green: {round(primary_sim.total_delivered_local_green_kwh, 3)} kWh "
                f"({alt_rule} comparison: {round(alt_sim.total_delivered_local_green_kwh, 3)} kWh); "
                f"storage round-trip loss: {round(primary_sim.total_storage_round_trip_loss_kwh, 3)} kWh; "
                f"park-consolidated internal settlement net: {consolidated_net:.2f} {currency}."
            ),
        }
    else:
        summary = {
            "zh-CN": (
                f"已完成多户分账与绿电归属确定性复核（主规则：{discharge_rule}，对照：{alt_rule}，未配置年度红线阈值）。"
                f"全期物理自发自用 {round(primary_sim.total_physical_self_consumed_kwh, 3)} kWh，"
                f"到户交付本地绿电 {round(primary_sim.total_delivered_local_green_kwh, 3)} kWh"
                f"（对照 {alt_rule}：{round(alt_sim.total_delivered_local_green_kwh, 3)} kWh），"
                f"储能往返损耗 {round(primary_sim.total_storage_round_trip_loss_kwh, 3)} kWh，"
                f"园区合并内部结算净差额 {consolidated_net:.2f} {currency}。"
            ),
            "en-US": (
                f"Completed deterministic multi-tenant billing and green attribution audit "
                f"(primary: {discharge_rule}, comparison: {alt_rule}; no annual thresholds configured). "
                f"Physical self-consumption: {round(primary_sim.total_physical_self_consumed_kwh, 3)} kWh; "
                f"delivered local green: {round(primary_sim.total_delivered_local_green_kwh, 3)} kWh "
                f"({alt_rule} comparison: {round(alt_sim.total_delivered_local_green_kwh, 3)} kWh); "
                f"storage round-trip loss: {round(primary_sim.total_storage_round_trip_loss_kwh, 3)} kWh; "
                f"park-consolidated internal settlement net: {consolidated_net:.2f} {currency}."
            ),
        }

    # Charts
    charts: list[dict[str, Any]] = []
    if primary_sim.annual:
        x_years = [f"Y{rec.year_index}" for rec in primary_sim.annual]
        annual_chart_series: list[dict[str, Any]] = [
            {
                "id": f"delivered_{discharge_rule}",
                "label": {
                    "zh-CN": f"到户本地绿电（{discharge_rule}）",
                    "en-US": f"Delivered Local Green ({discharge_rule})",
                },
                "unit": "kWh",
                "values": [_r6(rec.delivered_local_green_kwh) for rec in primary_sim.annual],
            },
            {
                "id": f"delivered_{alt_rule}",
                "label": {
                    "zh-CN": f"到户本地绿电对照（{alt_rule}）",
                    "en-US": f"Delivered Local Green ({alt_rule})",
                },
                "unit": "kWh",
                "values": [_r6(rec.delivered_local_green_kwh) for rec in alt_sim.annual],
            },
            {
                "id": "physical_self_consumed",
                "label": {"zh-CN": "项目物理自发自用绿电", "en-US": "Physical Self-Consumed Local Green"},
                "unit": "kWh",
                "values": [_r6(rec.physical_self_consumed_kwh) for rec in primary_sim.annual],
            },
        ]
        if has_solver_deliv:
            annual_chart_series.append(
                {
                    "id": "delivered_solver_linear",
                    "label": {"zh-CN": "求解器线性分源结果", "en-US": "Solver Linear Source Split"},
                    "unit": "kWh",
                    "values": [_r6(v) for v in solver_annual_deliv],
                }
            )
        charts.append(
            {
                "id": "annual_green_delivery_comparison",
                "title": {
                    "zh-CN": "年度本地绿电交付与分源规则对照",
                    "en-US": "Annual Local Green Delivery vs Discharge Rule Comparison",
                },
                "x_label": {"zh-CN": "运营年", "en-US": "Operation Year"},
                "y_label": {"zh-CN": "电量", "en-US": "Energy"},
                "y_unit": "kWh",
                "chart_type": "bar",
                "x_values": x_years,
                "series": annual_chart_series,
            }
        )

    if tenants:
        charts.append(
            {
                "id": "tenant_energy_mix",
                "title": {
                    "zh-CN": "各租户全期用电来源结构（选定出库规则）",
                    "en-US": "Per-Tenant Energy Supply Mix (Selected Rule)",
                },
                "x_label": {"zh-CN": "租户", "en-US": "Tenant"},
                "y_label": {"zh-CN": "电量", "en-US": "Energy"},
                "y_unit": "kWh",
                "chart_type": "bar",
                "x_values": [tn.tenant_id for tn in tenants],
                "series": [
                    {
                        "id": "local_green",
                        "label": {"zh-CN": "本地自产绿电", "en-US": "Delivered Local Green"},
                        "unit": "kWh",
                        "values": [
                            _r6(primary_sim.tenant_totals[tn.tenant_id]["delivered_local_green_kwh"])
                            for tn in tenants
                        ],
                    },
                    {
                        "id": "external_green",
                        "label": {"zh-CN": "外购绿电", "en-US": "Delivered External Green"},
                        "unit": "kWh",
                        "values": [
                            _r6(
                                primary_sim.tenant_totals[tn.tenant_id][
                                    "delivered_external_green_kwh"
                                ]
                            )
                            for tn in tenants
                        ],
                    },
                    {
                        "id": "grid",
                        "label": {"zh-CN": "普通非绿网电", "en-US": "Delivered Non-Green Grid"},
                        "unit": "kWh",
                        "values": [
                            _r6(primary_sim.tenant_totals[tn.tenant_id]["delivered_grid_kwh"])
                            for tn in tenants
                        ],
                    },
                ],
            }
        )

    report: dict[str, Any] = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": {
            "zh-CN": "多户账单与绿电归属评价报告",
            "en-US": "Multi-Tenant Billing & Green Attribution Report",
        },
        "evaluator": PLUGIN_REF,
        "summary": summary,
        "metrics": [
            {
                "id": "audit_compliance_status",
                "label": {"zh-CN": "逐年结转合规复核结论", "en-US": "Annual Carryover Audit Status"},
                "value": overall_status,
                "unit": "1",
            },
            {
                "id": "failed_years_count",
                "label": {"zh-CN": "未达标运营年数", "en-US": "Failed Operation Years Count"},
                "value": len(failed_years),
                "unit": "1",
            },
            {
                "id": "total_local_green_self_consumed_kwh",
                "label": {"zh-CN": "项目物理自发自用绿电量", "en-US": "Physical Self-Consumed Local Green"},
                "value": _r6(primary_sim.total_physical_self_consumed_kwh),
                "unit": "kWh",
            },
            {
                "id": "total_delivered_local_green_kwh",
                "label": {"zh-CN": "到户交付本地绿电量（选定规则）", "en-US": "Delivered Local Green (Selected Rule)"},
                "value": _r6(primary_sim.total_delivered_local_green_kwh),
                "unit": "kWh",
            },
            {
                "id": "total_delivered_local_green_alt_rule_kwh",
                "label": {"zh-CN": "到户交付本地绿电量（对照规则）", "en-US": "Delivered Local Green (Alternate Rule)"},
                "value": _r6(alt_sim.total_delivered_local_green_kwh),
                "unit": "kWh",
            },
            {
                "id": "total_storage_round_trip_loss_kwh",
                "label": {"zh-CN": "共享储能往返损耗电量", "en-US": "Shared Storage Round-Trip Loss"},
                "value": _r6(primary_sim.total_storage_round_trip_loss_kwh),
                "unit": "kWh",
            },
            {
                "id": "final_local_green_carryover_kwh",
                "label": {"zh-CN": "期末本地绿电库存结转量", "en-US": "End-of-Horizon Local Green Carryover"},
                "value": _r6(primary_sim.final_soc_by_source["local_green"]),
                "unit": "kWh",
            },
            {
                "id": "total_tenant_demand_kwh",
                "label": {"zh-CN": "园区租户总用电量", "en-US": "Total Tenant Electricity Demand"},
                "value": _r6(primary_sim.total_tenant_demand_kwh),
                "unit": "kWh",
            },
            {
                "id": "overall_delivered_green_share_pct",
                "label": {"zh-CN": "全期到户本地绿电占比", "en-US": "Overall Delivered Local Green Share"},
                "value": _r6(overall_deliv_share_pct),
                "unit": "%",
            },
            {
                "id": "overall_self_consumption_rate_pct",
                "label": {"zh-CN": "全期物理自发自用率", "en-US": "Overall Physical Self-Consumption Rate"},
                "value": _r6(overall_self_cons_pct),
                "unit": "%",
            },
            {
                "id": "total_tenant_bills",
                "label": {"zh-CN": "园区租户账单总额", "en-US": "Total Tenant Bills"},
                "value": op_grand_total,
                "unit": currency,
            },
            {
                "id": "consolidated_internal_settlement_net",
                "label": {"zh-CN": "园区合并口径内部结算净差额", "en-US": "Park-Consolidated Internal Settlement Net"},
                "value": consolidated_net,
                "unit": currency,
            },
        ],
        "charts": charts,
        "tables": [
            {
                "id": "annual_carryover_reconciliation",
                "title": {
                    "zh-CN": "年度分源结转、规则对照与合规复核对账表",
                    "en-US": "Annual Source Carryover, Rule Comparison & Compliance Reconciliation",
                },
                "columns": [
                    {"id": "operation_year", "label": {"zh-CN": "运营年", "en-US": "Year"}, "unit": "1"},
                    {
                        "id": "available_local_green_kwh",
                        "label": {"zh-CN": "可用本地绿电（含弃电）", "en-US": "Available Local Green"},
                        "unit": "kWh",
                    },
                    {
                        "id": "physical_self_consumed_kwh",
                        "label": {"zh-CN": "项目物理自发自用量", "en-US": "Physical Self-Consumed"},
                        "unit": "kWh",
                    },
                    {
                        "id": "delivered_local_green_selected_kwh",
                        "label": {
                            "zh-CN": f"到户本地绿电（{discharge_rule}）",
                            "en-US": f"Delivered Local Green ({discharge_rule})",
                        },
                        "unit": "kWh",
                    },
                    {
                        "id": "delivered_local_green_alt_kwh",
                        "label": {
                            "zh-CN": f"到户本地绿电对照（{alt_rule}）",
                            "en-US": f"Delivered Local Green ({alt_rule})",
                        },
                        "unit": "kWh",
                    },
                    {
                        "id": "delivered_local_green_solver_kwh",
                        "label": {
                            "zh-CN": "求解器线性分源结果",
                            "en-US": "Solver Linear Split",
                        },
                        "unit": "kWh",
                    },
                    {
                        "id": "storage_round_trip_loss_kwh",
                        "label": {"zh-CN": "储能总往返损耗", "en-US": "Total Storage Loss"},
                        "unit": "kWh",
                    },
                    {
                        "id": "local_green_storage_loss_kwh",
                        "label": {"zh-CN": "本地绿电储能损耗", "en-US": "Local Green Storage Loss"},
                        "unit": "kWh",
                    },
                    {
                        "id": "local_green_soc_start_kwh",
                        "label": {"zh-CN": "年初绿电库存", "en-US": "Start Local Green SOC"},
                        "unit": "kWh",
                    },
                    {
                        "id": "local_green_soc_end_kwh",
                        "label": {"zh-CN": "年末绿电库存", "en-US": "End Local Green SOC"},
                        "unit": "kWh",
                    },
                    {
                        "id": "local_green_carryover_delta_kwh",
                        "label": {"zh-CN": "绿电库存结转差 ΔE_local", "en-US": "Local Green ΔE"},
                        "unit": "kWh",
                    },
                    {
                        "id": "grid_carryover_delta_kwh",
                        "label": {"zh-CN": "网电库存结转差 ΔE_grid", "en-US": "Grid ΔE"},
                        "unit": "kWh",
                    },
                    {
                        "id": "self_consumption_rate_pct",
                        "label": {"zh-CN": "物理自发自用率", "en-US": "Self-Consumption Rate"},
                        "unit": "%",
                    },
                    {
                        "id": "delivered_green_share_pct",
                        "label": {"zh-CN": "到户绿电占比", "en-US": "Delivered Green Share"},
                        "unit": "%",
                    },
                    {
                        "id": "grid_export_share_pct",
                        "label": {"zh-CN": "上网电量占比", "en-US": "Grid Export Share"},
                        "unit": "%",
                    },
                    {
                        "id": "audit_status",
                        "label": {"zh-CN": "复核结论", "en-US": "Audit Verdict"},
                        "unit": "1",
                    },
                    {
                        "id": "audit_notes",
                        "label": {"zh-CN": "复核说明", "en-US": "Audit Notes"},
                        "unit": "1",
                    },
                ],
                "rows": annual_table_rows,
            },
            {
                "id": "tenant_attribution_and_bills",
                "title": {
                    "zh-CN": "分户绿电归属与内部电费账单汇总表",
                    "en-US": "Per-Tenant Green Attribution & Internal Billing Summary",
                },
                "columns": [
                    {"id": "tenant_id", "label": {"zh-CN": "租户 ID", "en-US": "Tenant ID"}, "unit": "1"},
                    {"id": "tenant_name", "label": {"zh-CN": "租户名称", "en-US": "Tenant Name"}, "unit": "1"},
                    {"id": "total_demand_kwh", "label": {"zh-CN": "总用电量", "en-US": "Total Demand"}, "unit": "kWh"},
                    {
                        "id": "delivered_local_green_kwh",
                        "label": {"zh-CN": "到户本地绿电", "en-US": "Delivered Local Green"},
                        "unit": "kWh",
                    },
                    {
                        "id": "delivered_external_green_kwh",
                        "label": {"zh-CN": "到户外购绿电", "en-US": "Delivered External Green"},
                        "unit": "kWh",
                    },
                    {
                        "id": "delivered_grid_kwh",
                        "label": {"zh-CN": "到户普通网电", "en-US": "Delivered Grid"},
                        "unit": "kWh",
                    },
                    {
                        "id": "delivered_green_share_pct",
                        "label": {"zh-CN": "本地绿电占比", "en-US": "Local Green Share"},
                        "unit": "%",
                    },
                    {
                        "id": "local_green_charge",
                        "label": {"zh-CN": "本地绿电费", "en-US": "Local Green Charge"},
                        "unit": currency,
                    },
                    {
                        "id": "external_green_charge",
                        "label": {"zh-CN": "外购绿电费", "en-US": "External Green Charge"},
                        "unit": currency,
                    },
                    {
                        "id": "grid_charge",
                        "label": {"zh-CN": "普通网电费", "en-US": "Grid Charge"},
                        "unit": currency,
                    },
                    {
                        "id": "fixed_fee",
                        "label": {"zh-CN": "固定服务费", "en-US": "Fixed Fee"},
                        "unit": currency,
                    },
                    {
                        "id": "total_bill",
                        "label": {"zh-CN": "账单总额", "en-US": "Total Bill"},
                        "unit": currency,
                    },
                    {
                        "id": "avg_unit_price",
                        "label": {"zh-CN": "综合到户均价", "en-US": "Avg Unit Price"},
                        "unit": f"{currency}/kWh",
                    },
                ],
                "rows": tenant_bill_rows,
            },
            {
                "id": "tenant_annual_breakdown",
                "title": {
                    "zh-CN": "分户逐年绿电交付与账单明细表",
                    "en-US": "Per-Tenant Annual Green Delivery & Bill Breakdown",
                },
                "columns": [
                    {"id": "operation_year", "label": {"zh-CN": "运营年", "en-US": "Year"}, "unit": "1"},
                    {"id": "tenant_id", "label": {"zh-CN": "租户 ID", "en-US": "Tenant ID"}, "unit": "1"},
                    {"id": "tenant_name", "label": {"zh-CN": "租户名称", "en-US": "Tenant Name"}, "unit": "1"},
                    {"id": "demand_kwh", "label": {"zh-CN": "用电量", "en-US": "Demand"}, "unit": "kWh"},
                    {
                        "id": "delivered_local_green_kwh",
                        "label": {
                            "zh-CN": f"到户本地绿电（{discharge_rule}）",
                            "en-US": f"Delivered Local Green ({discharge_rule})",
                        },
                        "unit": "kWh",
                    },
                    {
                        "id": "delivered_local_green_alt_kwh",
                        "label": {
                            "zh-CN": f"到户本地绿电对照（{alt_rule}）",
                            "en-US": f"Delivered Local Green ({alt_rule})",
                        },
                        "unit": "kWh",
                    },
                    {
                        "id": "delivered_external_green_kwh",
                        "label": {"zh-CN": "到户外购绿电", "en-US": "Delivered External Green"},
                        "unit": "kWh",
                    },
                    {
                        "id": "delivered_grid_kwh",
                        "label": {"zh-CN": "到户普通网电", "en-US": "Delivered Grid"},
                        "unit": "kWh",
                    },
                    {
                        "id": "delivered_green_share_pct",
                        "label": {"zh-CN": "本地绿电占比", "en-US": "Local Green Share"},
                        "unit": "%",
                    },
                    {
                        "id": "annual_bill",
                        "label": {"zh-CN": "年度账单", "en-US": "Annual Bill"},
                        "unit": currency,
                    },
                ],
                "rows": tenant_annual_rows,
            },
            {
                "id": "park_consolidated_settlement",
                "title": {
                    "zh-CN": "园区合并口径内部结算零差额抵销表",
                    "en-US": "Park-Consolidated Zero-Offset Internal Settlement Table",
                },
                "columns": [
                    {"id": "entity_id", "label": {"zh-CN": "主体标识", "en-US": "Entity ID"}, "unit": "1"},
                    {"id": "entity_role", "label": {"zh-CN": "主体角色", "en-US": "Entity Role"}, "unit": "1"},
                    {
                        "id": "local_green_settlement",
                        "label": {"zh-CN": "本地绿电内部结算", "en-US": "Local Green Settlement"},
                        "unit": currency,
                    },
                    {
                        "id": "external_green_settlement",
                        "label": {"zh-CN": "外购绿电内部结算", "en-US": "External Green Settlement"},
                        "unit": currency,
                    },
                    {
                        "id": "grid_settlement",
                        "label": {"zh-CN": "普通网电内部结算", "en-US": "Grid Settlement"},
                        "unit": currency,
                    },
                    {
                        "id": "fixed_fee_settlement",
                        "label": {"zh-CN": "固定服务费结算", "en-US": "Fixed Fee Settlement"},
                        "unit": currency,
                    },
                    {
                        "id": "net_internal_settlement",
                        "label": {"zh-CN": "内部结算净额", "en-US": "Net Internal Settlement"},
                        "unit": currency,
                    },
                ],
                "rows": settlement_rows,
            },
            {
                "id": "accounting_rules_disclosure",
                "title": {
                    "zh-CN": "绿电归属、结转与结算口径披露",
                    "en-US": "Green Attribution, Carryover & Settlement Rules Disclosure",
                },
                "columns": [
                    {"id": "item", "label": {"zh-CN": "口径项目", "en-US": "Rule Item"}, "unit": "1"},
                    {"id": "value", "label": {"zh-CN": "执行规则", "en-US": "Applied Rule"}, "unit": "1"},
                ],
                "rows": disclosure_rows,
            },
        ],
        "extensions": {
            "ies.multi_tenant_ledger": {
                "discharge_rule": discharge_rule,
                "alternate_rule": alt_rule,
                "currency": currency,
                "audit_status": overall_status,
                "compliance_passed": compliance_passed,
                "failed_years": failed_years,
                "violations": all_violations,
                "consolidated_internal_settlement_net": consolidated_net,
                "initial_storage_inventory_kwh": {
                    s: _r6(primary_sim.initial_soc_by_source[s]) for s in _SOURCE_KEYS
                },
                "final_storage_inventory_kwh": {
                    s: _r6(primary_sim.final_soc_by_source[s]) for s in _SOURCE_KEYS
                },
                "annual_audit": [
                    {
                        "operation_year": rec.year_index,
                        "physical_self_consumed_kwh": _r6(rec.physical_self_consumed_kwh),
                        "delivered_local_green_selected_kwh": _r6(rec.delivered_local_green_kwh),
                        "delivered_local_green_alt_kwh": _r6(
                            alt_sim.annual[i].delivered_local_green_kwh
                        ),
                        "delivered_local_green_solver_kwh": _r6(solver_annual_deliv[i]),
                        "solver_storage_green_charge_kwh": _r6(solver_annual_charge[i]),
                        "storage_round_trip_loss_kwh": _r6(rec.storage_round_trip_loss_kwh),
                        "local_green_storage_loss_kwh": _r6(rec.local_green_storage_loss_kwh),
                        "soc_start_kwh": {s: _r6(rec.soc_start[s]) for s in _SOURCE_KEYS},
                        "soc_end_kwh": {s: _r6(rec.soc_end[s]) for s in _SOURCE_KEYS},
                        "carryover_delta_kwh": {
                            s: _r6(rec.carryover_delta[s]) for s in _SOURCE_KEYS
                        },
                        "alt_soc_end_local_green_kwh": _r6(
                            alt_sim.annual[i].soc_end["local_green"]
                        ),
                        "solver_soc_end_local_green_kwh": _r6(solver_annual_soc_end[i]),
                        "self_consumption_rate_pct": _r6(rec.self_consumption_rate_pct),
                        "delivered_green_share_pct": _r6(rec.delivered_green_share_pct),
                        "grid_export_share_pct": _r6(rec.grid_export_share_pct),
                        "audit_status": (
                            "FAIL" if rec.year_index in failed_years else overall_status
                            if not has_any_threshold
                            else "PASS"
                        ),
                    }
                    for i, rec in enumerate(primary_sim.annual)
                ],
                "tenants": tenant_bills_ext,
            }
        },
    }

    work_out.mkdir(parents=True, exist_ok=True)
    (work_out / "evaluation_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    evaluate(work_in, work_out)


if __name__ == "__main__":
    main()
