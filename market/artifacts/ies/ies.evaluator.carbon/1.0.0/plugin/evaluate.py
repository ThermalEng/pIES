"""Operational Scope 1 + 2 CO2 & 3-way Green Electricity Evaluator (`ies.evaluator.carbon@1.0.0`)."""

from __future__ import annotations

import csv
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

PLUGIN_REF = "ies.evaluator.carbon@1.0.0"

RENEWABLE_PROTOTYPE_IDS: frozenset[str] = frozenset(
    {
        "ies.device.pv",
        "ies.device.wind_turbine",
        "ies.device.solar_pv_sample",
    }
)

# Built-in presets with exact SI conversion (kgCO2 per SI integrated unit: J or m³)
# so zero-config auto-collection works even when CO2 units are absent from unit_conversions.
PRESET_SPECS: dict[str, dict[str, Any]] = {
    "cn_grid_avg_2023": {
        "id": "cn_grid_avg_2023",
        "carrier": "electricity",
        "value": 0.5306,
        "unit": "kgCO2/kWh",
        "year": "2023",
        "si_kg_per_unit": 0.5306 / 3.6e6,
        "basis_zh": "cn_grid_avg_2023（2023年）：生态环境部、国家统计局 2025-12-31 公告全国平均电力因子",
        "basis_en": "cn_grid_avg_2023 (2023): MEE/NBS 2025-12-31 national avg electricity factor",
    },
    "cn_grid_excl_market_nonfossil_2023": {
        "id": "cn_grid_excl_market_nonfossil_2023",
        "carrier": "electricity",
        "value": 0.6096,
        "unit": "kgCO2/kWh",
        "year": "2023",
        "si_kg_per_unit": 0.6096 / 3.6e6,
        "basis_zh": (
            "cn_grid_excl_market_nonfossil_2023（2023年）："
            "生态环境部、国家统计局 2025-12-31 公告剔除市场化非化石电量因子"
        ),
        "basis_en": (
            "cn_grid_excl_market_nonfossil_2023 (2023): "
            "MEE/NBS 2025-12-31 excl. marketized non-fossil factor"
        ),
    },
    "cn_grid_fossil_2023": {
        "id": "cn_grid_fossil_2023",
        "carrier": "electricity",
        "value": 0.8273,
        "unit": "kgCO2/kWh",
        "year": "2023",
        "si_kg_per_unit": 0.8273 / 3.6e6,
        "basis_zh": (
            "cn_grid_fossil_2023（2023年）："
            "生态环境部、国家统计局 2025-12-31 公告全国化石能源电力因子"
        ),
        "basis_en": (
            "cn_grid_fossil_2023 (2023): "
            "MEE/NBS 2025-12-31 national fossil electricity factor"
        ),
    },
    "natural_gas_cn_thermal": {
        "id": "natural_gas_cn_thermal",
        "carrier": "gas",
        "value": 0.05554,
        "unit": "tCO2/GJ",
        "year": "2015",
        "si_kg_per_unit": 0.05554 * 1000.0 / 1e9,
        "basis_zh": "natural_gas_cn_thermal（发改办气候〔2015〕1722号）：15.3 tC/TJ × 99% × 44/12",
        "basis_en": "natural_gas_cn_thermal (CN NDRC 2015-1722): 15.3 tC/TJ × 99% × 44/12",
    },
    "natural_gas_ipcc": {
        "id": "natural_gas_ipcc",
        "carrier": "gas",
        "value": 0.0561,
        "unit": "tCO2/GJ",
        "year": "2006",
        "si_kg_per_unit": 0.0561 * 1000.0 / 1e9,
        "basis_zh": "natural_gas_ipcc（2006 IPCC）：Vol. 2 Ch. 2 Table 2.2 天然气缺省值",
        "basis_en": "natural_gas_ipcc (2006 IPCC): Vol. 2 Ch. 2 Table 2.2 natural gas default",
    },
    "natural_gas_cn_volume": {
        "id": "natural_gas_cn_volume",
        "carrier": "gas",
        "value": 2.162,
        "unit": "kgCO2/m³",
        "year": "2015",
        "si_kg_per_unit": 2.162,
        "basis_zh": "natural_gas_cn_volume（发改办气候〔2015〕1722号）：按 38.931 MJ/Nm³ 折算（单位记为 m³）",
        "basis_en": "natural_gas_cn_volume (CN NDRC 2015-1722): at 38.931 MJ/Nm³ NCV (unit m³)",
    },
    "purchased_heat_fossil_default": {
        "id": "purchased_heat_fossil_default",
        "carrier": "heat",
        "value": 0.11,
        "unit": "tCO2/GJ",
        "year": "2025",
        "si_kg_per_unit": 0.11 * 1000.0 / 1e9,
        "basis_zh": (
            "purchased_heat_fossil_default（发改环资〔2025〕910号附件4）："
            "化石外购热力缺省值（核电汽/余热须显式覆盖）"
        ),
        "basis_en": (
            "purchased_heat_fossil_default (NDRC 2025-910 Annex 4): "
            "fossil purchased heat default (override for nuclear/waste heat)"
        ),
    },
    "zero_carbon_energy": {
        "id": "zero_carbon_energy",
        "carrier": None,
        "value": 0.0,
        "unit": "tCO2/GJ",
        "year": "N/A",
        "si_kg_per_unit": 0.0,
        "basis_zh": "zero_carbon_energy：核电供汽/工业余热/零碳外购热力显式零碳覆盖",
        "basis_en": (
            "zero_carbon_energy: explicit zero-carbon override for "
            "nuclear steam / waste heat / zero-carbon heat"
        ),
    },
}

DEFAULT_ELECTRICITY_PRESETS: frozenset[str] = frozenset(
    {
        "cn_grid_avg_2023",
        "cn_grid_excl_market_nonfossil_2023",
        "cn_grid_fossil_2023",
    }
)
DEFAULT_GAS_THERMAL_PRESETS: frozenset[str] = frozenset(
    {
        "natural_gas_cn_thermal",
        "natural_gas_ipcc",
    }
)

_VOLUME_DIMS = ({"volume": 1}, {"volume": 1, "time": -1})
_ENERGY_OR_POWER_DIMS = ({"power": 1}, {"energy": 1})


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
    if not isinstance(canonical_text, str) or not canonical_text.strip():
        return {}
    parsed = json.loads(canonical_text)
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def _str_set(raw: Any, default: tuple[str, ...]) -> set[str]:
    if raw is None:
        return set(default)
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        raise ValueError(f"Selector parameter must be a list of non-empty strings: {raw!r}")
    return set(raw)


def _device_ref_set(raw: Any) -> set[str]:
    if raw is None:
        return set()
    if not isinstance(raw, list):
        raise ValueError(f"Device reference list must be a list: {raw!r}")
    out: set[str] = set()
    for item in raw:
        if isinstance(item, Mapping) and isinstance(item.get("instance_id"), str) and item["instance_id"]:
            out.add(item["instance_id"])
        else:
            raise ValueError(f"Invalid device reference entry: {item!r}")
    return out


def _port_ref_set(raw: Any) -> set[tuple[str, str]]:
    if raw is None:
        return set()
    if not isinstance(raw, list):
        raise ValueError(f"Port reference list must be a list: {raw!r}")
    out: set[tuple[str, str]] = set()
    for item in raw:
        if (
            isinstance(item, Mapping)
            and isinstance(item.get("instance_id"), str)
            and item["instance_id"]
            and isinstance(item.get("interface"), str)
            and item["interface"]
        ):
            out.add((item["instance_id"], item["interface"]))
        else:
            raise ValueError(f"Invalid port reference entry: {item!r}")
    return out


def _read_parameter_series_csv(path: Path) -> list[float]:
    values: list[float] = []
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None or [c.strip() for c in header] != ["step", "value"]:
            raise ValueError(f"Expected step,value CSV header in {path}, got {header!r}")
        for row in reader:
            if not row:
                continue
            values.append(float(row[1]))
    return values


def _unit_spec(unit_conversions: Mapping[str, Any], unit: str) -> Mapping[str, Any]:
    spec = unit_conversions.get(unit)
    if isinstance(spec, Mapping) and "to_si" in spec:
        return spec
    raise ValueError(f"Missing unit_conversions entry for {unit!r}")


def _external_tariff_direction(
    inst: str, iface: str, artifact_devices: Mapping[str, Any]
) -> str | None:
    dev = artifact_devices.get(inst)
    if not isinstance(dev, Mapping) or dev.get("asset_origin") != "existing":
        return None
    econ = dev.get("economics")
    if not isinstance(econ, Mapping):
        return None
    tariffs = econ.get("energy_tariffs")
    if not isinstance(tariffs, Mapping):
        return None
    tariff = tariffs.get(iface)
    if not isinstance(tariff, Mapping):
        return None
    direction = str(tariff.get("direction") or "")
    return direction or None


def _integrate_port_series_si(
    vals: Sequence[float],
    port_to_si: float,
    port_dims: Mapping[str, Any],
    step_s: float,
) -> list[float]:
    is_rate = dict(port_dims) == {"power": 1} or int(port_dims.get("time", 0)) < 0
    mult = port_to_si * step_s if is_rate else port_to_si
    return [float(v) * mult for v in vals]


def _integrated_display_unit(port_unit: str, port_dims: Mapping[str, Any]) -> tuple[str, float]:
    dims = dict(port_dims)
    if dims in ({"power": 1}, {"energy": 1}):
        if port_unit == "GJ":
            return "GJ", 1e9
        return "kWh", 3.6e6
    if dims in ({"volume": 1}, {"volume": 1, "time": -1}):
        return "m³", 1.0
    if dims in ({"mass": 1}, {"mass": 1, "time": -1}):
        return "kg", 1.0
    return port_unit, 1.0


def _port_metadata(
    inst: str,
    iface: str,
    artifact_devices: Mapping[str, Any],
    device_models: Mapping[str, Any],
    series_by_port: Mapping[tuple[str, str], Mapping[str, Any]],
) -> tuple[str, str]:
    carrier = ""
    unit = ""
    model = device_models.get(inst)
    if isinstance(model, Mapping):
        ifaces = model.get("interfaces")
        if isinstance(ifaces, Mapping) and isinstance(ifaces.get(iface), Mapping):
            meta = ifaces[iface]
            carrier = str(meta.get("carrier") or "")
            unit = str(meta.get("unit") or "")
    dev = artifact_devices.get(inst)
    if isinstance(dev, Mapping):
        ifaces = dev.get("interfaces")
        if isinstance(ifaces, Mapping) and isinstance(ifaces.get(iface), Mapping):
            meta = ifaces[iface]
            if not carrier:
                carrier = str(meta.get("carrier") or "")
            if not unit:
                unit = str(meta.get("unit") or "")
    entry = series_by_port.get((inst, iface))
    if isinstance(entry, Mapping) and not unit:
        unit = str(entry.get("unit") or "")
    return carrier, unit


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


def _has_electric_in_interface(
    dev: Mapping[str, Any], model: Mapping[str, Any] | None
) -> bool:
    for container in (model, dev):
        if not isinstance(container, Mapping):
            continue
        ifaces = container.get("interfaces")
        if not isinstance(ifaces, Mapping):
            continue
        for spec in ifaces.values():
            if not isinstance(spec, Mapping):
                continue
            itype = str(spec.get("type") or "")
            carrier = str(spec.get("carrier") or "")
            if itype == "in" and (carrier == "electricity" or carrier.startswith("electricity_")):
                return True
    return False


def _is_electric_demand_device(
    dev: Mapping[str, Any], model: Mapping[str, Any] | None
) -> bool:
    proto = dev.get("source_prototype")
    proto_id = str(proto.get("id") or "") if isinstance(proto, Mapping) else ""
    is_load = dev.get("category") == "load" or proto_id == "ies.device.electric_load"
    return is_load and _has_electric_in_interface(dev, model)


def _resolve_binding_scope(
    raw_scope: Any,
    carrier: str,
    port_dims: Mapping[str, Any],
    iface: str,
) -> str:
    if raw_scope in ("scope1", "scope2"):
        return str(raw_scope)
    if raw_scope not in (None, "", "auto"):
        raise ValueError(f"Unsupported scope value: {raw_scope!r}")
    c_low = carrier.strip().lower()
    if c_low:
        if c_low in ("electricity", "heat") or c_low.startswith(
            ("electricity_", "heat_", "steam", "cooling")
        ):
            return "scope2"
        return "scope1"
    dims = dict(port_dims)
    if dims in (
        {"volume": 1},
        {"volume": 1, "time": -1},
        {"mass": 1},
        {"mass": 1, "time": -1},
    ):
        return "scope1"
    if "gas" in iface.lower() or "fuel" in iface.lower():
        return "scope1"
    return "scope2"


def _resolve_annual_boundaries(
    time_axis: Mapping[str, Any], step_count: int
) -> list[tuple[int, int, int]]:
    raw_bounds = time_axis.get("annual_boundaries")
    if isinstance(raw_bounds, list) and raw_bounds:
        out: list[tuple[int, int, int]] = []
        for idx, pair in enumerate(raw_bounds, start=1):
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError(f"Invalid time_axis.annual_boundaries[{idx - 1}]: {pair!r}")
            lo = max(0, min(int(pair[0]), step_count))
            hi = max(lo, min(int(pair[1]), step_count))
            out.append((idx, lo, hi))
        return out
    return [(1, 0, step_count)]


def _scope_label(scope: str, *, is_offset: bool = False) -> dict[str, str]:
    if is_offset:
        if scope == "scope1":
            return {"zh-CN": "范围 1（外送抵扣）", "en-US": "Scope 1 (Export Offset)"}
        return {"zh-CN": "范围 2（外送抵扣）", "en-US": "Scope 2 (Export Offset)"}
    if scope == "scope1":
        return {"zh-CN": "范围 1（直接）", "en-US": "Scope 1 (Direct)"}
    return {"zh-CN": "范围 2（间接）", "en-US": "Scope 2 (Indirect)"}


def _mode_label(mode: str) -> dict[str, str]:
    if mode == "auto_purchase":
        return {"zh-CN": "自动归集", "en-US": "Auto-collected"}
    if mode == "export_offset":
        return {"zh-CN": "外送抵扣", "en-US": "Export offset"}
    if mode == "explicit_offset":
        return {"zh-CN": "显式绑定（外送抵扣）", "en-US": "Explicit binding (export offset)"}
    return {"zh-CN": "显式绑定", "en-US": "Explicit binding"}


def _fmt_pct_zh(val: float | None) -> str:
    return f"{val}%" if val is not None else "不可用（分母为 0）"


def _fmt_pct_en(val: float | None) -> str:
    return f"{val}%" if val is not None else "N/A (zero denominator)"


def evaluate(work_in: Path, work_out: Path) -> None:
    """Compute Scope 1+2 CO2 emissions, annual breakdown, and 3-way green electricity KPIs."""
    solution = _read_json(work_in / "solution.json")
    if not isinstance(solution, Mapping):
        raise TypeError("evaluator /work/in/solution.json must be a JSON object")

    request, parameters = _load_request_and_parameters(work_in)
    artifact_doc = _parse_artifact_doc(request)
    artifact_devices: Mapping[str, Any] = (
        artifact_doc.get("devices") if isinstance(artifact_doc.get("devices"), Mapping) else {}
    )
    device_models: Mapping[str, Any] = (
        request.get("device_models") if isinstance(request.get("device_models"), Mapping) else {}
    )
    port_network = (
        request.get("port_network") if isinstance(request.get("port_network"), Mapping) else {}
    )
    closed_ports: set[str] = {
        str(p) for p in (port_network.get("closed_ports") or ()) if isinstance(p, str)
    }

    time_axis = request.get("time_axis") if isinstance(request.get("time_axis"), Mapping) else {}
    step_hours = float(time_axis.get("step_hours", 1.0))
    step_s = float(time_axis.get("step_s", step_hours * 3600.0))
    unit_conversions = (
        request.get("unit_conversions")
        if isinstance(request.get("unit_conversions"), Mapping)
        else {}
    )
    series_manifest = (
        request.get("series_manifest")
        if isinstance(request.get("series_manifest"), Mapping)
        else {}
    )
    param_series_entries = (
        series_manifest.get("parameters")
        if isinstance(series_manifest.get("parameters"), list)
        else []
    )

    auto_collect = bool(parameters.get("auto_collect_external_purchases", True))
    allow_export_offset = bool(parameters.get("allow_export_offset", False))

    default_elec_preset = str(
        parameters.get("default_electricity_factor_preset") or "cn_grid_avg_2023"
    )
    if default_elec_preset not in DEFAULT_ELECTRICITY_PRESETS:
        raise ValueError(
            f"Unsupported default_electricity_factor_preset: {default_elec_preset!r}"
        )

    default_gas_thermal_preset = str(
        parameters.get("default_gas_thermal_factor_preset") or "natural_gas_cn_thermal"
    )
    if default_gas_thermal_preset not in DEFAULT_GAS_THERMAL_PRESETS:
        raise ValueError(
            f"Unsupported default_gas_thermal_factor_preset: {default_gas_thermal_preset!r}"
        )

    raw_bindings = parameters.get("emission_bindings")
    emission_bindings: list[Mapping[str, Any]] = (
        list(raw_bindings) if isinstance(raw_bindings, list) else []
    )
    excluded_ports = _port_ref_set(parameters.get("excluded_ports"))

    explicit_renewable = _device_ref_set(parameters.get("renewable_devices"))
    if explicit_renewable:
        renewable_instances = explicit_renewable
    elif artifact_devices:
        renewable_instances = {
            inst
            for inst, dev in artifact_devices.items()
            if isinstance(dev, Mapping) and _is_renewable_device(dev)
        }
    else:
        renewable_instances = set()

    explicit_demand = _device_ref_set(parameters.get("demand_devices"))
    if explicit_demand:
        demand_instances = explicit_demand
    elif artifact_devices:
        demand_instances = {
            inst
            for inst, dev in artifact_devices.items()
            if isinstance(dev, Mapping)
            and _is_electric_demand_device(
                dev,
                device_models.get(inst) if isinstance(device_models.get(inst), Mapping) else None,
            )
        }
    else:
        demand_instances = set()

    grid_import_var_ids = _str_set(
        parameters.get("grid_import_variable_ids"), ("electricity_import",)
    )
    grid_export_var_ids = _str_set(
        parameters.get("grid_export_variable_ids"), ("electricity_export",)
    )
    gen_var_ids = _str_set(parameters.get("generation_variable_ids"), ("electric_out",))
    curt_var_ids = _str_set(parameters.get("curtailment_variable_ids"), ("curtailment",))
    demand_var_ids = _str_set(parameters.get("demand_variable_ids"), ("electricity_in",))

    solver_summary = solution.get("solver_summary") or {}
    feasible = bool(solver_summary.get("has_feasible_solution"))
    raw_series = solution.get("series") or {}
    step_count = 0
    series_by_port: dict[tuple[str, str], Mapping[str, Any]] = {}

    supply_kw_by_step: list[float] = []
    grid_export_kw_by_step: list[float] = []
    renewable_kw_by_step: list[float] = []
    renewable_curt_kw_by_step: list[float] = []
    demand_kw_by_step: list[float] = []

    kw_to_si = (
        float(_unit_spec(unit_conversions, "kW")["to_si"]) if "kW" in unit_conversions else 1000.0
    )

    def _accumulate_kw(target: list[float], values: Sequence[Any], port_unit: str) -> None:
        if port_unit == "kW":
            scale = 1.0
        else:
            spec = _unit_spec(unit_conversions, port_unit)
            scale = float(spec["to_si"]) / kw_to_si
        if not target:
            target.extend(float(v) * scale for v in values)
        else:
            for idx, v in enumerate(values):
                target[idx] += float(v) * scale

    if feasible and isinstance(raw_series, Mapping) and raw_series:
        for entry in raw_series.values():
            if not isinstance(entry, Mapping):
                continue
            vals = entry.get("values") or ()
            step_count = max(step_count, len(vals))
            var = str(entry.get("variable_id") or "")
            unit = str(entry.get("unit") or "")
            inst = str(entry.get("instance_id") or "")
            if inst and var:
                series_by_port[(inst, var)] = entry

            unit_dims: Mapping[str, Any] = {}
            if unit in unit_conversions and isinstance(unit_conversions[unit], Mapping):
                raw_dims = unit_conversions[unit].get("dims")
                if isinstance(raw_dims, Mapping):
                    unit_dims = raw_dims

            is_power = unit == "kW" or dict(unit_dims) == {"power": 1}
            if not is_power:
                continue

            if var in grid_import_var_ids:
                _accumulate_kw(supply_kw_by_step, vals, unit)
            elif var in gen_var_ids:
                _accumulate_kw(supply_kw_by_step, vals, unit)
                if inst in renewable_instances:
                    _accumulate_kw(renewable_kw_by_step, vals, unit)

            if var in grid_export_var_ids:
                _accumulate_kw(grid_export_kw_by_step, vals, unit)

            if inst in renewable_instances and var in curt_var_ids:
                _accumulate_kw(renewable_curt_kw_by_step, vals, unit)

            if inst in demand_instances and var in demand_var_ids:
                _accumulate_kw(demand_kw_by_step, vals, unit)

    if step_count == 0:
        step_count = int(time_axis.get("point_count") or 1)
    for bucket in (
        supply_kw_by_step,
        grid_export_kw_by_step,
        renewable_kw_by_step,
        renewable_curt_kw_by_step,
        demand_kw_by_step,
    ):
        if not bucket:
            bucket.extend([0.0] * step_count)

    # Index explicit bindings to override auto-collected ports cleanly.
    explicit_ports: set[tuple[str, str]] = set()
    for idx, binding in enumerate(emission_bindings):
        port_ref = binding.get("port")
        factor_ref = binding.get("factor")
        if not isinstance(port_ref, Mapping) or not isinstance(factor_ref, Mapping):
            raise ValueError(f"Invalid emission_bindings[{idx}] entry")
        explicit_ports.add((str(port_ref["instance_id"]), str(port_ref["interface"])))

    # Accumulate Scope 1 & Scope 2 emissions in full double precision (kgCO2 per step).
    scope1_step_kg = [0.0] * step_count
    scope2_step_kg = [0.0] * step_count
    tco2_to_kg = (
        float(_unit_spec(unit_conversions, "tCO2")["to_si"])
        if "tCO2" in unit_conversions
        else 1000.0
    )

    source_records: list[dict[str, Any]] = []

    def _apply_preset_port(
        *,
        inst: str,
        iface: str,
        preset_id: str,
        scope: str,
        mode: str,
        sign: float,
    ) -> None:
        preset = PRESET_SPECS[preset_id]
        label = f"{inst}.{iface}"
        if not feasible:
            source_records.append(
                {
                    "label": label,
                    "scope": scope,
                    "mode": mode,
                    "is_offset": sign < 0.0,
                    "consumption": 0.0,
                    "unit": "-",
                    "factor_text": f"{preset['value']} {preset['unit']}",
                    "basis": {"zh-CN": preset["basis_zh"], "en-US": preset["basis_en"]},
                    "co2_tonnes_exact": 0.0,
                }
            )
            return

        entry = series_by_port.get((inst, iface))
        if entry is None:
            if sign < 0.0 or f"{inst}.{iface}" in closed_ports:
                vals = [0.0] * step_count
                _, fallback_unit = _port_metadata(
                    inst, iface, artifact_devices, device_models, series_by_port
                )
                port_unit = fallback_unit or "kW"
            else:
                raise ValueError(
                    f"Auto-collected external purchase port {inst}.{iface} "
                    "not found in engineering solution series"
                )
        else:
            vals = [float(v) for v in (entry.get("values") or ())]
            port_unit = str(entry.get("unit") or "")

        port_spec = _unit_spec(unit_conversions, port_unit)
        port_to_si = float(port_spec["to_si"])
        port_dims = port_spec.get("dims") if isinstance(port_spec.get("dims"), Mapping) else {}
        integrated_si = _integrate_port_series_si(vals, port_to_si, port_dims, step_s)

        si_factor = float(preset["si_kg_per_unit"])
        target_bucket = scope1_step_kg if scope == "scope1" else scope2_step_kg
        port_co2_kg = 0.0
        for step_idx, isi in enumerate(integrated_si):
            step_kg = sign * isi * si_factor
            target_bucket[step_idx] += step_kg
            port_co2_kg += step_kg

        disp_unit, disp_div = _integrated_display_unit(port_unit, port_dims)
        source_records.append(
            {
                "label": label,
                "scope": scope,
                "mode": mode,
                "is_offset": sign < 0.0,
                "consumption": round(sum(integrated_si) / disp_div, 6),
                "unit": disp_unit,
                "factor_text": f"{preset['value']} {preset['unit']}",
                "basis": {"zh-CN": preset["basis_zh"], "en-US": preset["basis_en"]},
                "co2_tonnes_exact": port_co2_kg / tco2_to_kg,
            }
        )

    # 1. Zero-config auto-collection of external boundary purchase (and optional sale offset) ports.
    if (auto_collect or allow_export_offset) and artifact_devices:
        for inst in sorted(artifact_devices.keys()):
            dev = artifact_devices[inst]
            if not isinstance(dev, Mapping) or dev.get("asset_origin") != "existing":
                continue
            econ = dev.get("economics")
            if not isinstance(econ, Mapping):
                continue
            tariffs = econ.get("energy_tariffs")
            if not isinstance(tariffs, Mapping):
                continue
            for iface in sorted(tariffs.keys()):
                tariff = tariffs[iface]
                if not isinstance(tariff, Mapping):
                    continue
                if (inst, iface) in excluded_ports or (inst, iface) in explicit_ports:
                    continue
                direction = str(tariff.get("direction") or "")
                carrier, port_unit = _port_metadata(
                    inst, iface, artifact_devices, device_models, series_by_port
                )

                if direction == "purchase" and auto_collect:
                    if carrier not in ("electricity", "gas", "heat"):
                        raise ValueError(
                            f"Unknown carrier {carrier!r} on active external purchase port "
                            f"{inst}.{iface}; bind an explicit emission factor in emission_bindings "
                            f"or exclude via excluded_ports."
                        )
                    port_dims: dict[str, Any] = {}
                    if port_unit:
                        pspec = _unit_spec(unit_conversions, port_unit)
                        raw_d = pspec.get("dims")
                        if isinstance(raw_d, Mapping):
                            port_dims = dict(raw_d)

                    if carrier == "electricity":
                        if port_dims not in _ENERGY_OR_POWER_DIMS:
                            raise ValueError(
                                f"External electricity purchase port {inst}.{iface} has "
                                f"unsupported unit {port_unit!r} (dims={port_dims}); "
                                "bind explicitly in emission_bindings."
                            )
                        _apply_preset_port(
                            inst=inst,
                            iface=iface,
                            preset_id=default_elec_preset,
                            scope="scope2",
                            mode="auto_purchase",
                            sign=1.0,
                        )
                    elif carrier == "gas":
                        if port_dims in _VOLUME_DIMS:
                            gas_preset = "natural_gas_cn_volume"
                        elif port_dims in _ENERGY_OR_POWER_DIMS:
                            gas_preset = default_gas_thermal_preset
                        else:
                            raise ValueError(
                                f"External gas purchase port {inst}.{iface} has "
                                f"unsupported unit {port_unit!r} (dims={port_dims}); "
                                "bind explicitly in emission_bindings."
                            )
                        _apply_preset_port(
                            inst=inst,
                            iface=iface,
                            preset_id=gas_preset,
                            scope="scope1",
                            mode="auto_purchase",
                            sign=1.0,
                        )
                    else:  # carrier == "heat"
                        if port_dims not in _ENERGY_OR_POWER_DIMS:
                            raise ValueError(
                                f"External heat purchase port {inst}.{iface} has "
                                f"unsupported unit {port_unit!r} (dims={port_dims}); "
                                "bind explicitly in emission_bindings."
                            )
                        _apply_preset_port(
                            inst=inst,
                            iface=iface,
                            preset_id="purchased_heat_fossil_default",
                            scope="scope2",
                            mode="auto_purchase",
                            sign=1.0,
                        )
                elif direction == "sale" and allow_export_offset:
                    if carrier not in ("electricity", "heat"):
                        continue
                    port_dims = {}
                    if port_unit:
                        pspec = _unit_spec(unit_conversions, port_unit)
                        raw_d = pspec.get("dims")
                        if isinstance(raw_d, Mapping):
                            port_dims = dict(raw_d)
                    if carrier == "electricity" and port_dims in _ENERGY_OR_POWER_DIMS:
                        _apply_preset_port(
                            inst=inst,
                            iface=iface,
                            preset_id=default_elec_preset,
                            scope="scope2",
                            mode="export_offset",
                            sign=-1.0,
                        )
                    elif carrier == "heat" and port_dims in _ENERGY_OR_POWER_DIMS:
                        _apply_preset_port(
                            inst=inst,
                            iface=iface,
                            preset_id="purchased_heat_fossil_default",
                            scope="scope2",
                            mode="export_offset",
                            sign=-1.0,
                        )

    # 2. Explicit emission_bindings (override auto-collected ports or bind additional ports).
    for idx, binding in enumerate(emission_bindings):
        port_ref = binding["port"]
        factor_ref = binding["factor"]
        inst = str(port_ref["instance_id"])
        iface = str(port_ref["interface"])
        label = str(binding.get("label") or f"{inst}.{iface}")
        carrier, meta_unit = _port_metadata(
            inst, iface, artifact_devices, device_models, series_by_port
        )
        is_export_offset = (
            allow_export_offset
            and _external_tariff_direction(inst, iface, artifact_devices) == "sale"
        )
        sign = -1.0 if is_export_offset else 1.0
        binding_mode = "explicit_offset" if is_export_offset else "explicit"

        fkind = factor_ref.get("kind")
        if fkind == "constant":
            factor_text = f"{factor_ref['value']} {factor_ref['unit']}"
            basis_text = {
                "zh-CN": "显式常数因子绑定",
                "en-US": "Explicit constant factor binding",
            }
        elif fkind == "dataset_column":
            factor_text = f"dataset #{factor_ref.get('dataset_id')}.{factor_ref.get('column')}"
            basis_text = {
                "zh-CN": "显式逐时动态因子序列绑定",
                "en-US": "Explicit dynamic time-series factor binding",
            }
        else:
            raise ValueError(f"Unsupported factor_reference kind: {fkind!r}")

        if not feasible:
            scope = _resolve_binding_scope(binding.get("scope"), carrier, {}, iface)
            source_records.append(
                {
                    "label": label,
                    "scope": scope,
                    "mode": binding_mode,
                    "is_offset": is_export_offset,
                    "consumption": 0.0,
                    "unit": "-",
                    "factor_text": factor_text,
                    "basis": basis_text,
                    "co2_tonnes_exact": 0.0,
                }
            )
            continue

        entry = series_by_port.get((inst, iface))
        if entry is None:
            raise ValueError(f"Bound port {inst}.{iface} not found in engineering solution series")

        vals = [float(v) for v in (entry.get("values") or ())]
        port_unit = str(entry.get("unit") or meta_unit)
        port_spec = _unit_spec(unit_conversions, port_unit)
        port_to_si = float(port_spec["to_si"])
        port_dims = port_spec.get("dims") if isinstance(port_spec.get("dims"), Mapping) else {}
        integrated_si = _integrate_port_series_si(vals, port_to_si, port_dims, step_s)

        if fkind == "constant":
            f_unit = str(factor_ref["unit"])
            f_to_si = float(_unit_spec(unit_conversions, f_unit)["to_si"])
            f_vals = [float(factor_ref["value"])] * len(integrated_si)
        else:
            expected_path = f"emission_bindings.{idx}.factor"
            matched_pm = next(
                (
                    pm
                    for pm in param_series_entries
                    if isinstance(pm, Mapping)
                    and (
                        pm.get("param_path") == expected_path
                        or (
                            pm.get("dataset_id") == factor_ref.get("dataset_id")
                            and pm.get("column") == factor_ref.get("column")
                        )
                    )
                ),
                None,
            )
            if matched_pm is None:
                raise ValueError(f"Missing series_manifest.parameters entry for {expected_path!r}")
            f_unit = str(matched_pm["unit"])
            factor_text = f"dataset #{factor_ref.get('dataset_id')}.{factor_ref.get('column')} ({f_unit})"
            f_to_si = float(_unit_spec(unit_conversions, f_unit)["to_si"])
            if isinstance(matched_pm.get("values"), list):
                f_vals = [float(v) for v in matched_pm["values"]]
            else:
                f_vals = _read_parameter_series_csv(work_in / str(matched_pm["path"]))

        if len(f_vals) != len(integrated_si):
            raise ValueError(
                f"Dynamic factor length {len(f_vals)} != series length {len(integrated_si)} for {label!r}"
            )

        scope = _resolve_binding_scope(binding.get("scope"), carrier, port_dims, iface)
        target_bucket = scope1_step_kg if scope == "scope1" else scope2_step_kg

        binding_co2_kg = 0.0
        for step_idx, (isi, fv) in enumerate(zip(integrated_si, f_vals, strict=True)):
            step_kg = sign * isi * fv * f_to_si
            target_bucket[step_idx] += step_kg
            binding_co2_kg += step_kg

        disp_unit, disp_div = _integrated_display_unit(port_unit, port_dims)
        source_records.append(
            {
                "label": label,
                "scope": scope,
                "mode": binding_mode,
                "is_offset": is_export_offset,
                "consumption": round(sum(integrated_si) / disp_div, 6),
                "unit": disp_unit,
                "factor_text": factor_text,
                "basis": basis_text,
                "co2_tonnes_exact": binding_co2_kg / tco2_to_kg,
            }
        )

    # 3. Totals & annual breakdown (full precision accumulation, rounded only at serialization).
    co2_step_kg_exact = [s1 + s2 for s1, s2 in zip(scope1_step_kg, scope2_step_kg, strict=True)]
    scope1_co2_exact = sum(scope1_step_kg) / tco2_to_kg
    scope2_co2_exact = sum(scope2_step_kg) / tco2_to_kg
    total_co2_exact = scope1_co2_exact + scope2_co2_exact

    annual_bounds = _resolve_annual_boundaries(time_axis, step_count)
    operation_years = max(1, int(time_axis.get("operation_years", len(annual_bounds))))

    scope1_co2_tonnes = round(scope1_co2_exact, 6)
    scope2_co2_tonnes = round(scope2_co2_exact, 6)
    total_co2_tonnes = round(total_co2_exact, 6)
    annual_avg_co2_tonnes = round(total_co2_exact / operation_years, 6)

    annual_extension: list[dict[str, Any]] = []
    annual_table_rows: list[list[Any]] = []
    for year_idx, lo, hi in annual_bounds:
        y_s1 = round(sum(scope1_step_kg[lo:hi]) / tco2_to_kg, 6)
        y_s2 = round(sum(scope2_step_kg[lo:hi]) / tco2_to_kg, 6)
        y_tot = round((sum(scope1_step_kg[lo:hi]) + sum(scope2_step_kg[lo:hi])) / tco2_to_kg, 6)
        annual_extension.append(
            {
                "operation_year": year_idx,
                "scope1_co2_tonnes": y_s1,
                "scope2_co2_tonnes": y_s2,
                "total_co2_tonnes": y_tot,
            }
        )
        annual_table_rows.append([year_idx, y_s1, y_s2, y_tot])
    annual_table_rows.append(
        [
            {"zh-CN": "全期合计", "en-US": "Horizon Total"},
            scope1_co2_tonnes,
            scope2_co2_tonnes,
            total_co2_tonnes,
        ]
    )

    # 4. Strict 3-way Green Electricity KPIs.
    # Numerator & denominator of green_demand_share_pct share the exact campus net electricity
    # consumption boundary net_campus_elec_kw[t] = max(0, total_supply_kw[t] - grid_export_kw[t]),
    # covering end-use electric loads, electric conversion devices (e.g. heat pumps/chillers), and
    # storage net absorption/losses so 0 <= local_green_kw[t] <= net_campus_elec_kw[t] identically.
    local_green_kw_by_step = [
        max(0.0, ren_kw - exp_kw)
        for ren_kw, exp_kw in zip(renewable_kw_by_step, grid_export_kw_by_step, strict=True)
    ]
    non_sync_export_kwh_exact = (
        sum(
            max(0.0, exp_kw - ren_kw)
            for ren_kw, exp_kw in zip(renewable_kw_by_step, grid_export_kw_by_step, strict=True)
        )
        * step_hours
    )
    non_sync_export_kwh = round(non_sync_export_kwh_exact, 6)
    net_campus_elec_kw_by_step = [
        max(0.0, sup_kw - exp_kw)
        for sup_kw, exp_kw in zip(supply_kw_by_step, grid_export_kw_by_step, strict=True)
    ]
    ren_avail_kw_by_step = [
        ren_kw + curt_kw
        for ren_kw, curt_kw in zip(renewable_kw_by_step, renewable_curt_kw_by_step, strict=True)
    ]

    total_renewable_kwh_exact = sum(renewable_kw_by_step) * step_hours
    total_curt_kwh_exact = sum(renewable_curt_kw_by_step) * step_hours
    total_ren_avail_kwh_exact = sum(ren_avail_kw_by_step) * step_hours
    total_local_green_kwh_exact = sum(local_green_kw_by_step) * step_hours
    total_supply_kwh_exact = sum(supply_kw_by_step) * step_hours
    total_campus_elec_kwh_exact = sum(net_campus_elec_kw_by_step) * step_hours
    total_demand_kwh_exact = sum(demand_kw_by_step) * step_hours

    non_sync_export_detected = (
        feasible and total_renewable_kwh_exact > 0.0 and non_sync_export_kwh_exact > 1e-9
    )

    total_renewable_kwh = round(total_renewable_kwh_exact, 6)
    total_renewable_curtailment_kwh = round(total_curt_kwh_exact, 6)
    total_local_green_kwh = round(total_local_green_kwh_exact, 6)
    total_demand_kwh = round(total_demand_kwh_exact, 6)

    renewable_supply_share_pct = (
        round((total_renewable_kwh_exact / total_supply_kwh_exact) * 100.0, 4)
        if feasible and total_supply_kwh_exact > 0.0
        else None
    )
    green_self_consumption_rate_pct = (
        round((total_local_green_kwh_exact / total_ren_avail_kwh_exact) * 100.0, 4)
        if feasible and total_ren_avail_kwh_exact > 0.0
        else None
    )
    green_demand_share_pct = (
        round((total_local_green_kwh_exact / total_campus_elec_kwh_exact) * 100.0, 4)
        if feasible and total_campus_elec_kwh_exact > 0.0
        else None
    )

    # 5. Downsample stepwise chart series when step_count > 2000.
    x_steps = [f"t{idx}" for idx in range(step_count)]
    max_chart_points = 1000
    if step_count > 2000:
        chart_x_steps: list[str] = []
        chart_supply_kw: list[float] = []
        chart_renewable_kw: list[float] = []
        chart_local_green_kw: list[float] = []
        chart_co2_kg: list[float] = []
        for b in range(max_chart_points):
            lo = (b * step_count) // max_chart_points
            hi = ((b + 1) * step_count) // max_chart_points
            if hi <= lo:
                hi = lo + 1
            span = hi - lo
            chart_x_steps.append(x_steps[lo])
            chart_supply_kw.append(round(sum(supply_kw_by_step[lo:hi]) / span, 6))
            chart_renewable_kw.append(round(sum(renewable_kw_by_step[lo:hi]) / span, 6))
            chart_local_green_kw.append(round(sum(local_green_kw_by_step[lo:hi]) / span, 6))
            chart_co2_kg.append(round(sum(co2_step_kg_exact[lo:hi]) / span, 6))
    else:
        chart_x_steps = x_steps
        chart_supply_kw = [round(v, 6) for v in supply_kw_by_step]
        chart_renewable_kw = [round(v, 6) for v in renewable_kw_by_step]
        chart_local_green_kw = [round(v, 6) for v in local_green_kw_by_step]
        chart_co2_kg = [round(v, 6) for v in co2_step_kg_exact]

    # 6. Build source breakdown bar chart & disclosure table.
    bar_x_values = [item["label"] for item in source_records] or ["—"]
    bar_values = [round(item["co2_tonnes_exact"], 6) for item in source_records] or [0.0]

    source_table_rows: list[list[Any]] = []
    for item in source_records:
        item_co2 = round(item["co2_tonnes_exact"], 6)
        share = (
            round((item["co2_tonnes_exact"] / total_co2_exact) * 100.0, 4)
            if total_co2_exact != 0.0
            else 0.0
        )
        source_table_rows.append(
            [
                item["label"],
                _scope_label(item["scope"], is_offset=item["is_offset"]),
                _mode_label(item["mode"]),
                item["consumption"],
                item["unit"],
                item["factor_text"],
                item["basis"],
                item_co2,
                share,
            ]
        )
    source_table_rows.append(
        [
            {"zh-CN": "合计（范围 1 + 范围 2）", "en-US": "Total (Scope 1 + Scope 2)"},
            {"zh-CN": "范围 1+2", "en-US": "Scope 1+2"},
            {"zh-CN": "汇总", "en-US": "Summary"},
            total_co2_tonnes,
            "tCO2",
            "—",
            {
                "zh-CN": "按冻结因子汇总全期运行排放",
                "en-US": "Sum of operational emissions under frozen factors",
            },
            total_co2_tonnes,
            100.0 if total_co2_exact != 0.0 else 0.0,
        ]
    )

    summary_zh = (
        f"总碳排放：{total_co2_tonnes} tCO2（范围 1：{scope1_co2_tonnes} tCO2，"
        f"范围 2：{scope2_co2_tonnes} tCO2，年均 {annual_avg_co2_tonnes} tCO2/a）；"
        f"可再生占总供给 {_fmt_pct_zh(renewable_supply_share_pct)}，"
        f"自发自用率 {_fmt_pct_zh(green_self_consumption_rate_pct)}，"
        f"本地绿电占总用电 {_fmt_pct_zh(green_demand_share_pct)}。"
    )
    summary_en = (
        f"Total CO2: {total_co2_tonnes} tCO2 (Scope 1: {scope1_co2_tonnes} tCO2, "
        f"Scope 2: {scope2_co2_tonnes} tCO2, avg {annual_avg_co2_tonnes} tCO2/a); "
        f"renewable supply share {_fmt_pct_en(renewable_supply_share_pct)}, "
        f"self-consumption {_fmt_pct_en(green_self_consumption_rate_pct)}, "
        f"local green demand share {_fmt_pct_en(green_demand_share_pct)}."
    )
    if non_sync_export_detected:
        summary_zh += (
            f" 提示：检测到 {non_sync_export_kwh} kWh 外送电发生在可再生能源非同步出力时段"
            "（如储能跨步放电上网或其他发电外送），逐时同步口径下的绿电自发自用率"
            "（green_self_consumption_rate_pct）与本地绿电占总用电比"
            "（green_demand_share_pct）可能高估实际绿电留存。"
        )
        summary_en += (
            f" Warning: {non_sync_export_kwh} kWh of grid export occurred outside synchronous "
            "renewable output (e.g., cross-step storage discharge export or other generation); "
            "synchronous green_self_consumption_rate_pct and green_demand_share_pct may "
            "overstate actual green retention."
        )

    tables: list[dict[str, Any]] = [
        {
            "id": "co2_source_breakdown",
            "title": {
                "zh-CN": "分源碳排放明细与冻结因子披露",
                "en-US": "CO2 Source Breakdown & Frozen Factor Disclosure",
            },
            "columns": [
                {"id": "source", "label": {"zh-CN": "排放源", "en-US": "Source"}},
                {"id": "scope", "label": {"zh-CN": "核算范围", "en-US": "Scope"}},
                {"id": "binding_mode", "label": {"zh-CN": "归集方式", "en-US": "Mode"}},
                {"id": "consumption", "label": {"zh-CN": "累计能量/用量", "en-US": "Quantity"}},
                {"id": "unit", "label": {"zh-CN": "单位", "en-US": "Unit"}},
                {"id": "factor", "label": {"zh-CN": "冻结排放因子", "en-US": "Frozen Factor"}},
                {
                    "id": "factor_basis",
                    "label": {"zh-CN": "因子预设与依据", "en-US": "Factor Preset & Basis"},
                },
                {"id": "co2_tonnes", "label": {"zh-CN": "碳排放量", "en-US": "CO2"}, "unit": "tCO2"},
                {"id": "share_pct", "label": {"zh-CN": "排放占比", "en-US": "CO2 Share"}, "unit": "%"},
            ],
            "rows": source_table_rows,
        },
        {
            "id": "annual_co2_emissions",
            "title": {
                "zh-CN": "逐年二氧化碳排放明细",
                "en-US": "Annual CO2 Emissions Breakdown",
            },
            "columns": [
                {
                    "id": "operation_year",
                    "label": {"zh-CN": "运营年", "en-US": "Operation Year"},
                },
                {
                    "id": "scope1_co2_tonnes",
                    "label": {"zh-CN": "范围 1 直接排放", "en-US": "Scope 1 Direct CO2"},
                    "unit": "tCO2",
                },
                {
                    "id": "scope2_co2_tonnes",
                    "label": {"zh-CN": "范围 2 间接排放", "en-US": "Scope 2 Indirect CO2"},
                    "unit": "tCO2",
                },
                {
                    "id": "total_co2_tonnes",
                    "label": {"zh-CN": "年度总排放", "en-US": "Total CO2"},
                    "unit": "tCO2",
                },
            ],
            "rows": annual_table_rows,
        },
    ]
    if non_sync_export_detected:
        tables.append(
            {
                "id": "green_accounting_disclosure",
                "title": {
                    "zh-CN": "绿电逐时同步核算边界提示",
                    "en-US": "Synchronous Green Electricity Accounting Caveat",
                },
                "columns": [
                    {"id": "item", "label": {"zh-CN": "披露项", "en-US": "Item"}},
                    {"id": "value", "label": {"zh-CN": "数值", "en-US": "Value"}},
                    {"id": "unit", "label": {"zh-CN": "单位", "en-US": "Unit"}},
                    {"id": "note", "label": {"zh-CN": "口径说明", "en-US": "Disclosure Note"}},
                ],
                "rows": [
                    [
                        {
                            "zh-CN": "非同步时段外送电量",
                            "en-US": "Non-synchronous grid export",
                        },
                        non_sync_export_kwh,
                        "kWh",
                        {
                            "zh-CN": (
                                f"检测到 {non_sync_export_kwh} kWh 外送电发生在可再生能源非同步出力时段"
                                "（例如储能跨步放电上网或其他机组外送）。本评价器采用逐时同步口径"
                                " local_green_kw[t] = max(0, P_ren[t] - P_export[t])，不追踪储能跨步绿电再外送，"
                                "因此绿电自发自用率（green_self_consumption_rate_pct）与本地绿电占总用电比"
                                "（green_demand_share_pct）可能高估实际绿电留存。"
                            ),
                            "en-US": (
                                f"Detected {non_sync_export_kwh} kWh of grid export outside synchronous "
                                "renewable output (e.g., cross-step storage discharge export or other "
                                "generation). This evaluator computes local_green_kw[t] = max(0, P_ren[t] - P_export[t]) "
                                "under a synchronous stepwise boundary without cross-step storage green tracking, "
                                "so green_self_consumption_rate_pct and green_demand_share_pct may overstate "
                                "actual green retention."
                            ),
                        },
                    ]
                ],
            }
        )

    report = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": {
            "zh-CN": "碳排放与绿电评价报告",
            "en-US": "Carbon & Green Electricity Report",
        },
        "evaluator": PLUGIN_REF,
        "summary": {
            "zh-CN": summary_zh,
            "en-US": summary_en,
        },
        "metrics": [
            {
                "id": "total_co2_tonnes",
                "label": {"zh-CN": "总二氧化碳排放量", "en-US": "Total CO2 Emissions"},
                "value": total_co2_tonnes,
                "unit": "tCO2",
            },
            {
                "id": "scope1_co2_tonnes",
                "label": {"zh-CN": "范围 1 直接碳排放", "en-US": "Scope 1 Direct CO2 Emissions"},
                "value": scope1_co2_tonnes,
                "unit": "tCO2",
            },
            {
                "id": "scope2_co2_tonnes",
                "label": {"zh-CN": "范围 2 间接碳排放", "en-US": "Scope 2 Indirect CO2 Emissions"},
                "value": scope2_co2_tonnes,
                "unit": "tCO2",
            },
            {
                "id": "annual_avg_co2_tonnes",
                "label": {"zh-CN": "年均二氧化碳排放量", "en-US": "Annual Average CO2 Emissions"},
                "value": annual_avg_co2_tonnes,
                "unit": "tCO2/a",
            },
            {
                "id": "renewable_supply_share_pct",
                "label": {
                    "zh-CN": "可再生能源发电占总供给比",
                    "en-US": "Renewable Share of Total Supply",
                },
                "value": renewable_supply_share_pct,
                "unit": "%",
            },
            {
                "id": "green_self_consumption_rate_pct",
                "label": {"zh-CN": "绿电自发自用率", "en-US": "Green Self-Consumption Rate"},
                "value": green_self_consumption_rate_pct,
                "unit": "%",
            },
            {
                "id": "green_demand_share_pct",
                "label": {
                    "zh-CN": "本地绿电占总用电比",
                    "en-US": "Local Green Share of Electric Demand",
                },
                "value": green_demand_share_pct,
                "unit": "%",
            },
            {
                "id": "total_renewable_kwh",
                "label": {"zh-CN": "可再生能源实际发电量", "en-US": "Actual Renewable Generation"},
                "value": total_renewable_kwh,
                "unit": "kWh",
            },
            {
                "id": "total_renewable_curtailment_kwh",
                "label": {"zh-CN": "可再生能源弃电量", "en-US": "Renewable Curtailment"},
                "value": total_renewable_curtailment_kwh,
                "unit": "kWh",
            },
            {
                "id": "total_local_green_kwh",
                "label": {
                    "zh-CN": "本地自发自用绿电量",
                    "en-US": "Locally Consumed Green Electricity",
                },
                "value": total_local_green_kwh,
                "unit": "kWh",
            },
            {
                "id": "total_demand_kwh",
                "label": {"zh-CN": "末端电负荷总量", "en-US": "Total Electric Demand"},
                "value": total_demand_kwh,
                "unit": "kWh",
            },
        ],
        "charts": [
            {
                "id": "hourly_dispatch_and_emissions",
                "title": {
                    "zh-CN": "逐时供电、可再生与本地绿电出力及碳排放趋势",
                    "en-US": "Stepwise Supply, Renewable, Local Green Power & CO2",
                },
                "x_label": {"zh-CN": "时间步", "en-US": "Step"},
                "y_label": {"zh-CN": "功率 / 排放量", "en-US": "Power / CO2"},
                "y_unit": "kW",
                "chart_type": "line",
                "x_values": chart_x_steps,
                "series": [
                    {
                        "id": "total_supply_kw",
                        "label": {"zh-CN": "系统总供电功率", "en-US": "Total Supply Power"},
                        "unit": "kW",
                        "values": chart_supply_kw,
                    },
                    {
                        "id": "renewable_output_kw",
                        "label": {"zh-CN": "可再生能源发电功率", "en-US": "Renewable Output"},
                        "unit": "kW",
                        "values": chart_renewable_kw,
                    },
                    {
                        "id": "local_green_kw",
                        "label": {"zh-CN": "本地自发自用绿电功率", "en-US": "Local Green Power"},
                        "unit": "kW",
                        "values": chart_local_green_kw,
                    },
                    {
                        "id": "step_co2_kg",
                        "label": {"zh-CN": "步长碳排放", "en-US": "Step CO2"},
                        "unit": "kgCO2",
                        "values": chart_co2_kg,
                    },
                ],
            },
            {
                "id": "co2_source_breakdown",
                "title": {
                    "zh-CN": "分源碳排放构成",
                    "en-US": "CO2 Emissions by Source",
                },
                "x_label": {"zh-CN": "排放源", "en-US": "Source"},
                "y_label": {"zh-CN": "碳排放量", "en-US": "Emissions"},
                "y_unit": "tCO2",
                "chart_type": "bar",
                "x_values": bar_x_values,
                "series": [
                    {
                        "id": "co2_tonnes",
                        "label": {"zh-CN": "碳排放量", "en-US": "CO2 Emissions"},
                        "unit": "tCO2",
                        "values": bar_values,
                    }
                ],
            },
        ],
        "tables": tables,
        "extensions": {
            "ies.annual_co2_tonnes": annual_extension,
            "ies.green_accounting": {
                "method": "synchronous_stepwise",
                "non_synchronous_export_detected": non_sync_export_detected,
                "non_synchronous_export_kwh": non_sync_export_kwh,
            },
        },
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
