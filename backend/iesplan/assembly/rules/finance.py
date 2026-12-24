"""设备内聚经济配置与地区财税快照校验（1.8.0: ASM-FIN-001 / ASM-BIND-002 / ASM-TAR-001）。

消费不可变 ``EffectiveFinanceConfig`` 密封对象（含地区通用 ``tax_categories``），
按实例 ``asset_origin``（``existing`` / ``new``）严格二分校验 ``devices.<id>.economics``：
- ``existing``：仅允许单向非负端口 ``energy_tariffs``（常量 / 分时序列 /
  按自然月梯度计价）及可选 ``max_capacity_charge``，禁止 ``construction`` / ``maintenance``；
- ``new``：仅允许有序 ``construction[]`` 多科目列表与混合相加 ``maintenance[]`` 列表，
  禁止 ``energy_tariffs``。
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from math import isfinite
from pathlib import Path
from typing import Any

from iesplan.assembly.diags import (
    ASM_COST_BIND_INVALID,
    ASM_FIN_INVALID,
    ASM_TAR_INVALID,
)
from iesplan.assembly.diags import make_asm_diag as make_diag
from iesplan.core.diagnostics import Diagnostic
from iesplan.core.econ_units import (
    DIM_POWER as _DIM_POWER,
)
from iesplan.core.econ_units import (
    DIM_TIME as _DIM_TIME,
)
from iesplan.core.econ_units import (
    add_dimensions,
    driver_dimensions,
    resolve_tariff_aggregation,
)
from iesplan.core.units import UnitError, dims_of, normalize_unit
from iesplan.core.yamlmini import YamlParseError
from iesplan.finance import (
    DAY_POINTS,
    CapitalTaxCategory,
    EffectiveFinanceConfig,
    FinanceTripletError,
    Money,
    OperatingTaxCategory,
    SeriesMeta,
    effective_from_yaml,
)


def nonnegative_instance_lower_bound(
    spec: Any,
    instance: Mapping[str, Any],
    descriptor: Any,
    *,
    instance_id: str,
    planning_variables: Mapping[str, Any],
) -> bool:
    """检查经规划变量接管后的端口有效流量下界是否非负（>= 0）。"""
    if spec.minimum_property_ref is None:
        return spec.minimum is not None and spec.minimum >= 0

    name = spec.minimum_property_ref
    property_spec = descriptor.properties.get(name)
    if property_spec is None:
        return False
    for variable in planning_variables.values():
        if not isinstance(variable, Mapping) or (
            variable.get("device_ref"),
            variable.get("parameter"),
        ) != (instance_id, name):
            continue
        lower = variable.get("lower_bound")
        if lower is None:
            return True
        if isinstance(lower, bool) or not isinstance(lower, (int, str)):
            return False
        try:
            bound = Decimal(lower)
        except (InvalidOperation, ValueError):
            return False
        return bound.is_finite() and bound >= 0
    override = (instance.get("properties") or {}).get(name)
    value = override.get("value") if isinstance(override, Mapping) else property_spec.value
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and isfinite(value)
        and value >= 0
    )


def _fail(
    diags: list[Diagnostic],
    code: str,
    field: str,
    reason: str,
    extra: dict[str, Any] | None = None,
    object_type: str = "assembly",
    object_id: str = "",
) -> None:
    params: dict[str, Any] = {"reason": reason}
    if extra:
        params.update(extra)
    loc: dict[str, Any] = {"object_type": object_type, "field": field}
    if object_id:
        loc["object_id"] = object_id
    diags.append(make_diag(code, severity="error", blocking=True, params=params, location=loc))


def _fin_fail(diags: list[Diagnostic], field: str, reason: str, extra: dict[str, Any] | None = None) -> None:
    _fail(diags, ASM_FIN_INVALID, field, reason, extra)


def _cost_fail(
    diags: list[Diagnostic],
    field: str,
    reason: str,
    extra: dict[str, Any] | None = None,
    object_id: str = "",
) -> None:
    _fail(diags, ASM_COST_BIND_INVALID, field, reason, extra, object_type="device", object_id=object_id)


def _tar_fail(
    diags: list[Diagnostic],
    field: str,
    reason: str,
    extra: dict[str, Any] | None = None,
    object_id: str = "",
) -> None:
    _fail(diags, ASM_TAR_INVALID, field, reason, extra, object_type="device", object_id=object_id)


def resolve_finance_snapshot(
    doc: Mapping[str, Any],
    package_dir: str | Path | None,
    finance_snapshots: Mapping[str, EffectiveFinanceConfig] | None,
    diags: list[Diagnostic],
) -> EffectiveFinanceConfig | None:
    """finance 精确引用 → 密封有效财税快照（引用缺失/解析失败/身份不符阻断）。"""
    finance = doc.get("finance") or {}
    ref = finance.get("ref") or {}
    kind = ref.get("kind")
    declared_profile = finance.get("profile_id")
    snapshot: EffectiveFinanceConfig | None = None
    if kind == "object":
        object_id = ref.get("object_id")
        snapshot = (finance_snapshots or {}).get(object_id)
        if snapshot is None:
            _fin_fail(diags, "finance.ref.object_id", "snapshot_unavailable", {"object_id": object_id})
            return None
    elif kind == "relative_file":
        if package_dir is None:
            _fin_fail(diags, "finance.ref.path", "package_dir_required", {"path": ref.get("path")})
            return None
        full_path = Path(package_dir) / str(ref.get("path"))
        try:
            text = full_path.read_bytes().decode("utf-8")
        except (OSError, ValueError) as exc:
            _fin_fail(
                diags,
                "finance.ref.path",
                "file_unreadable",
                {"path": str(full_path), "detail": str(exc)},
            )
            return None
        try:
            snapshot = effective_from_yaml(text)
        except (YamlParseError, FinanceTripletError) as exc:
            _fin_fail(
                diags,
                "finance.ref.path",
                "snapshot_invalid",
                {"path": str(full_path), "detail": str(exc)},
            )
            return None
    else:
        return None
    if snapshot.profile_id != declared_profile:
        _fin_fail(
            diags,
            "finance.profile_id",
            "snapshot_profile_mismatch",
            {"declared": declared_profile, "actual": snapshot.profile_id},
        )
        return None
    return snapshot


def _normalize_price_unit(raw_unit: str) -> str:
    from iesplan.core.unitparse import UnitParseError, parse_unit_string

    stripped = (raw_unit or "").strip()
    if not stripped:
        return stripped
    try:
        canon, _ = parse_unit_string(stripped)
        return canon
    except UnitParseError:
        return stripped


def _resolve_price_series_meta(
    source: Mapping[str, Any],
    *,
    field: str,
    package_dir: str | Path | None,
    dataset_contents: Mapping[str, Mapping[str, Any]] | None,
    diags: list[Diagnostic],
    object_id: str,
) -> SeriesMeta | None:
    """解析价格曲线的 SeriesMeta（统一按 ies.device-data 解析，并回写 content/column/series_meta）。"""
    from iesplan.devices.datacontract2 import (
        canonicalize_device_data_v2,
        resolve_device_data_column,
    )

    path_val = source.get("path")
    explicit_col = source.get("column") if isinstance(source.get("column"), str) else None

    if isinstance(path_val, str) and path_val:
        if dataset_contents and path_val in dataset_contents:
            entry = dataset_contents[path_val]
            if isinstance(entry, Mapping) and isinstance(entry.get("meta"), Mapping):
                meta_d = entry["meta"]
                cols = [c for c in (meta_d.get("column_order") or ()) if c != "step"]
                col_name, col_err = resolve_device_data_column(cols, "price", explicit_col)
                if col_name is None:
                    _tar_fail(
                        diags,
                        f"{field}.column" if explicit_col else f"{field}.path",
                        "price_column_unresolved",
                        {"reason": col_err, "column": explicit_col or "price"},
                        object_id,
                    )
                    return None
                src_mode = meta_d.get("source_mode")
                if src_mode == "data_raw":
                    _tar_fail(diags, f"{field}.path", "price_data_raw_forbidden", {}, object_id)
                    return None
                if isinstance(src_mode, str) and source.get("mode") and src_mode != source.get("mode"):
                    _tar_fail(
                        diags,
                        f"{field}.mode",
                        "price_source_mode_mismatch",
                        {"expected": source.get("mode"), "actual": src_mode},
                        object_id,
                    )
                    return None
                unit = _normalize_price_unit(str((meta_d.get("units") or {}).get(col_name) or ""))
                res_str = str(meta_d.get("resolution") or "")
                row_count = int(meta_d.get("row_count") or 0)
                if isinstance(source, dict):
                    oid_val = str(entry.get("object_id") or "")
                    if oid_val:
                        source["content"] = {
                            "object_id": oid_val,
                            "media_type": str(entry.get("media_type") or "text/csv"),
                        }
                    source["column"] = col_name
                    source["series_meta"] = {
                        "resolution": res_str,
                        "point_count": row_count,
                        "unit": unit,
                    }
                try:
                    return SeriesMeta(resolution=res_str, point_count=row_count, unit=unit)
                except FinanceTripletError as exc:
                    _tar_fail(
                        diags,
                        f"{field}.series_meta",
                        "invalid_series_meta",
                        {"detail": str(exc)},
                        object_id,
                    )
                    return None

        raw_bytes: bytes | None = None
        entry_oid: str = ""
        entry_media: str = "text/csv"
        if dataset_contents and path_val in dataset_contents:
            entry = dataset_contents[path_val]
            if isinstance(entry, Mapping):
                entry_oid = str(entry.get("object_id") or "")
                entry_media = str(entry.get("media_type") or "text/csv")
                content = entry.get("data") if "data" in entry else entry.get("content")
                if isinstance(content, (bytes, bytearray)):
                    raw_bytes = bytes(content)
                elif isinstance(content, str):
                    raw_bytes = content.encode("utf-8")
        elif package_dir is not None:
            full_path = Path(package_dir) / path_val
            if full_path.is_file():
                try:
                    raw_bytes = full_path.read_bytes()
                    entry_oid = f"file:{path_val}"
                except OSError as exc:
                    _tar_fail(
                        diags,
                        f"{field}.path",
                        "price_file_unreadable",
                        {"detail": str(exc)},
                        object_id,
                    )
                    return None

        if raw_bytes is not None:
            res = canonicalize_device_data_v2(raw_bytes)
            if any(d.blocking for d in res.diagnostics):
                diags.extend(d for d in res.diagnostics if d.blocking)
                return None
            src_mode = res.meta.source_mode
            if src_mode == "data_raw":
                _tar_fail(diags, f"{field}.path", "price_data_raw_forbidden", {}, object_id)
                return None
            if src_mode and source.get("mode") and src_mode != source.get("mode"):
                _tar_fail(
                    diags,
                    f"{field}.mode",
                    "price_source_mode_mismatch",
                    {"expected": source.get("mode"), "actual": src_mode},
                    object_id,
                )
                return None
            cols = [c for c in res.column_order if c != "step"]
            col_name, col_err = resolve_device_data_column(cols, "price", explicit_col)
            if col_name is None:
                _tar_fail(
                    diags,
                    f"{field}.column" if explicit_col else f"{field}.path",
                    "price_column_unresolved",
                    {"reason": col_err, "column": explicit_col or "price"},
                    object_id,
                )
                return None
            unit = _normalize_price_unit(str(res.meta.units.get(col_name) or ""))
            row_count = len(res.steps)
            if isinstance(source, dict):
                if entry_oid:
                    source["content"] = {"object_id": entry_oid, "media_type": entry_media}
                source["column"] = col_name
                source["series_meta"] = {
                    "resolution": res.meta.resolution,
                    "point_count": row_count,
                    "unit": unit,
                }
            return SeriesMeta(
                resolution=res.meta.resolution,
                point_count=row_count,
                unit=unit,
            )

    if "series_meta" in source and source["series_meta"] is not None:
        try:
            sm = SeriesMeta.from_dict(source["series_meta"], field=f"{field}.series_meta")
            norm_u = _normalize_price_unit(sm.unit)
            if norm_u != sm.unit:
                return SeriesMeta(resolution=sm.resolution, point_count=sm.point_count, unit=norm_u)
            return sm
        except FinanceTripletError as exc:
            _tar_fail(diags, f"{field}.series_meta", "invalid_series_meta", {"detail": str(exc)}, object_id)
            return None

    if not isinstance(path_val, str) or not path_val:
        _tar_fail(diags, field, "price_series_meta_missing", None, object_id)
    return None


def _check_price_unit_dims(
    price_unit: str,
    port_unit: str,
    aggregation: str,
    currency: str,
    *,
    field: str,
    diags: list[Diagnostic],
    object_id: str,
) -> None:
    canon_price_unit = _normalize_price_unit(price_unit)
    if not (canon_price_unit == currency or canon_price_unit.startswith(f"{currency}/")):
        _tar_fail(
            diags,
            field,
            "price_currency_mismatch",
            {"expected_currency": currency, "actual_unit": price_unit},
            object_id,
        )
        return
    try:
        qty_dims = driver_dimensions(port_unit, aggregation)
        product = add_dimensions(dict(dims_of(canon_price_unit)), qty_dims)
        expected = dict(dims_of(currency))
    except UnitError as exc:
        _tar_fail(diags, field, "price_unit_invalid", {"detail": str(exc)}, object_id)
        return
    if product != expected:
        _tar_fail(
            diags,
            field,
            "price_dimension_mismatch",
            {"price_unit": price_unit, "port_unit": port_unit, "aggregation": aggregation},
            object_id,
        )


def _check_existing_economics(
    dev_id: str,
    dev: Mapping[str, Any],
    economics: Mapping[str, Any],
    descriptor: Any,
    snapshot: EffectiveFinanceConfig,
    *,
    baseline_resolution: str | None,
    baseline_start_year: int | None = None,
    baseline_operation_years: int | None = None,
    planning_variables: Mapping[str, Any],
    package_dir: str | Path | None,
    dataset_contents: Mapping[str, Mapping[str, Any]] | None,
    diags: list[Diagnostic],
) -> None:
    base_field = f"devices.{dev_id}.economics"
    for forbidden in ("construction", "maintenance"):
        if forbidden in economics:
            _cost_fail(
                diags,
                f"{base_field}.{forbidden}",
                "existing_device_forbids_capex_or_maintenance",
                {"field": forbidden},
                dev_id,
            )
    tariffs = economics.get("energy_tariffs") or {}
    if not isinstance(tariffs, Mapping):
        return

    for iface_id, entry in sorted(tariffs.items()):
        tfield = f"{base_field}.energy_tariffs.{iface_id}"
        spec = descriptor.interfaces.get(iface_id)
        if spec is None:
            _tar_fail(diags, tfield, "interface_unknown", {"interface": iface_id}, dev_id)
            continue
        if spec.type not in ("in", "out"):
            _tar_fail(
                diags,
                tfield,
                "tariff_requires_unidirectional_port",
                {"interface": iface_id, "type": spec.type},
                dev_id,
            )
            continue
        if not nonnegative_instance_lower_bound(
            spec,
            dev,
            descriptor,
            instance_id=dev_id,
            planning_variables=planning_variables,
        ):
            _tar_fail(
                diags,
                tfield,
                "tariff_requires_nonnegative_port",
                {"interface": iface_id},
                dev_id,
            )
            continue

        cat_id = entry.get("tax_category")
        cat = snapshot.tax_categories.get(cat_id)
        if cat is None:
            _tar_fail(
                diags,
                f"{tfield}.tax_category",
                "tax_category_unknown",
                {"tax_category": cat_id},
                dev_id,
            )
            continue
        if not isinstance(cat, OperatingTaxCategory):
            _tar_fail(
                diags,
                f"{tfield}.tax_category",
                "tariff_requires_operating_category",
                {"tax_category": cat_id, "actual_kind": cat.kind},
                dev_id,
            )
            continue
        if cat.usage == "maintenance":
            _tar_fail(
                diags,
                f"{tfield}.tax_category",
                "tariff_forbids_maintenance_category",
                {"tax_category": cat_id, "usage": cat.usage},
                dev_id,
            )
            continue
        if cat.carriers is not None and spec.carrier not in cat.carriers:
            _tar_fail(
                diags,
                f"{tfield}.tax_category",
                "tariff_category_carrier_mismatch",
                {
                    "tax_category": cat_id,
                    "carrier": spec.carrier,
                    "allowed_carriers": list(cat.carriers),
                },
                dev_id,
            )
            continue
        if entry.get("direction") == "sale" and cat.vat_rate.value > 0 and cat.credit_pool is None:
            _tar_fail(
                diags,
                f"{tfield}.tax_category",
                "sale_tariff_forbids_purchase_only_category",
                {"tax_category": cat_id},
                dev_id,
            )
            continue

        agg = resolve_tariff_aggregation(spec.unit, entry.get("aggregation"))
        pricing = entry.get("pricing") or {}
        pkind = pricing.get("kind")
        pfield = f"{tfield}.pricing"

        if pkind == "constant":
            try:
                price_m = Money.from_dict(pricing.get("value"), allow_negative=True, field=f"{pfield}.value")
            except FinanceTripletError as exc:
                _tar_fail(diags, f"{pfield}.value", "invalid_price_atom", {"detail": str(exc)}, dev_id)
            else:
                _check_price_unit_dims(
                    price_m.unit, spec.unit, agg, snapshot.currency,
                    field=f"{pfield}.value", diags=diags, object_id=dev_id,
                )
        elif pkind == "time_series":
            meta = _resolve_price_series_meta(
                pricing,
                field=pfield,
                package_dir=package_dir,
                dataset_contents=dataset_contents,
                diags=diags,
                object_id=dev_id,
            )
            if meta is not None:
                if baseline_resolution and meta.resolution != baseline_resolution:
                    _tar_fail(
                        diags,
                        pfield,
                        "price_resolution_mismatch",
                        {"expected": baseline_resolution, "actual": meta.resolution},
                        dev_id,
                    )
                if (
                    pricing.get("mode") == "data_full"
                    and meta.resolution in DAY_POINTS
                    and baseline_start_year is not None
                    and baseline_operation_years is not None
                ):
                    from iesplan.core.contracts.baseline import horizon_point_count

                    expected_pts = horizon_point_count(
                        meta.resolution, baseline_start_year, baseline_operation_years
                    )
                    if meta.point_count != expected_pts:
                        _tar_fail(
                            diags,
                            pfield,
                            "price_full_point_count_invalid",
                            {"expected": expected_pts, "actual": meta.point_count},
                            dev_id,
                        )
                _check_price_unit_dims(
                    meta.unit, spec.unit, agg, snapshot.currency,
                    field=pfield, diags=diags, object_id=dev_id,
                )
        elif pkind == "monthly_tiered":
            tiers = pricing.get("tiers") or []
            if len(tiers) < 2:
                _tar_fail(diags, f"{pfield}.tiers", "tiered_requires_at_least_two_tiers", None, dev_id)
            else:
                expected_qty_dims = driver_dimensions(spec.unit, agg)
                prev_up_to: Decimal | None = None
                prev_unit_norm: str | None = None
                for idx, tier in enumerate(tiers):
                    tr_field = f"{pfield}.tiers[{idx}]"
                    is_last = idx == len(tiers) - 1
                    up_to_raw = tier.get("up_to")
                    if is_last:
                        if up_to_raw is not None:
                            _tar_fail(
                                diags,
                                f"{tr_field}.up_to",
                                "last_tier_up_to_must_be_null",
                                None,
                                dev_id,
                            )
                    else:
                        if up_to_raw is None:
                            _tar_fail(
                                diags,
                                f"{tr_field}.up_to",
                                "non_final_tier_up_to_required",
                                None,
                                dev_id,
                            )
                        else:
                            try:
                                up_m = Money.from_dict(up_to_raw, field=f"{tr_field}.up_to")
                            except FinanceTripletError as exc:
                                _tar_fail(
                                    diags, f"{tr_field}.up_to", "invalid_tier_threshold",
                                    {"detail": str(exc)}, dev_id,
                                )
                            else:
                                if up_m.value <= 0:
                                    _tar_fail(
                                        diags,
                                        f"{tr_field}.up_to",
                                        "tier_up_to_must_be_positive",
                                        None,
                                        dev_id,
                                    )
                                try:
                                    u_dims = dict(dims_of(up_m.unit))
                                    u_norm = normalize_unit(up_m.unit)
                                except UnitError as exc:
                                    _tar_fail(
                                        diags, f"{tr_field}.up_to", "tier_unit_invalid",
                                        {"detail": str(exc)}, dev_id,
                                    )
                                else:
                                    if u_dims != expected_qty_dims:
                                        _tar_fail(
                                            diags,
                                            f"{tr_field}.up_to",
                                            "tier_threshold_dimension_mismatch",
                                            {"expected": expected_qty_dims, "actual": u_dims},
                                            dev_id,
                                        )
                                    elif prev_unit_norm is not None and u_norm != prev_unit_norm:
                                        _tar_fail(
                                            diags,
                                            f"{tr_field}.up_to",
                                            "tier_threshold_unit_mismatch",
                                            {"expected": prev_unit_norm, "actual": u_norm},
                                            dev_id,
                                        )
                                    else:
                                        prev_unit_norm = u_norm
                                        if prev_up_to is not None and up_m.value <= prev_up_to:
                                            _tar_fail(
                                                diags,
                                                f"{tr_field}.up_to",
                                                "tier_up_to_must_strictly_increase",
                                                {"prev": str(prev_up_to), "actual": str(up_m.value)},
                                                dev_id,
                                            )
                                        prev_up_to = up_m.value
                    try:
                        pr_m = Money.from_dict(
                            tier.get("price"), allow_negative=True, field=f"{tr_field}.price"
                        )
                    except FinanceTripletError as exc:
                        _tar_fail(
                            diags, f"{tr_field}.price", "invalid_price_atom", {"detail": str(exc)}, dev_id
                        )
                    else:
                        _check_price_unit_dims(
                            pr_m.unit, spec.unit, agg, snapshot.currency,
                            field=f"{tr_field}.price", diags=diags, object_id=dev_id,
                        )

        mcc = entry.get("max_capacity_charge")
        if mcc is not None:
            mfield = f"{tfield}.max_capacity_charge"
            if dict(dims_of(spec.unit)) != {_DIM_POWER: 1}:
                _tar_fail(
                    diags,
                    mfield,
                    "max_capacity_charge_requires_power_port",
                    {"unit": spec.unit},
                    dev_id,
                )
            raw_mcc_cat = mcc.get("tax_category")
            mcc_cat_id = raw_mcc_cat if raw_mcc_cat is not None else cat_id
            mcc_cat = snapshot.tax_categories.get(mcc_cat_id)
            if mcc_cat is None or not isinstance(mcc_cat, OperatingTaxCategory):
                _tar_fail(
                    diags,
                    f"{mfield}.tax_category" if raw_mcc_cat is not None else f"{tfield}.tax_category",
                    "max_capacity_requires_operating_category",
                    {"tax_category": mcc_cat_id},
                    dev_id,
                )
            elif mcc_cat.usage == "maintenance":
                _tar_fail(
                    diags,
                    f"{mfield}.tax_category" if raw_mcc_cat is not None else f"{tfield}.tax_category",
                    "max_capacity_forbids_maintenance_category",
                    {"tax_category": mcc_cat_id, "usage": mcc_cat.usage},
                    dev_id,
                )
            elif mcc_cat.carriers is not None and spec.carrier not in mcc_cat.carriers:
                _tar_fail(
                    diags,
                    f"{mfield}.tax_category" if raw_mcc_cat is not None else f"{tfield}.tax_category",
                    "max_capacity_category_carrier_mismatch",
                    {
                        "tax_category": mcc_cat_id,
                        "carrier": spec.carrier,
                        "allowed_carriers": list(mcc_cat.carriers),
                    },
                    dev_id,
                )
            try:
                rate_m = Money.from_dict(mcc.get("rate"), field=f"{mfield}.rate")
            except FinanceTripletError as exc:
                _tar_fail(diags, f"{mfield}.rate", "invalid_rate_atom", {"detail": str(exc)}, dev_id)
            else:
                if not rate_m.unit.startswith(f"{snapshot.currency}/"):
                    _tar_fail(
                        diags,
                        f"{mfield}.rate",
                        "rate_currency_mismatch",
                        {"expected_currency": snapshot.currency, "actual_unit": rate_m.unit},
                        dev_id,
                    )
                else:
                    prod = add_dimensions(dict(dims_of(rate_m.unit)), {_DIM_POWER: 1})
                    if prod != dict(dims_of(snapshot.currency)):
                        _tar_fail(
                            diags,
                            f"{mfield}.rate",
                            "rate_dimension_mismatch",
                            {"unit": rate_m.unit},
                            dev_id,
                        )


def _check_new_economics(
    dev_id: str,
    dev: Mapping[str, Any],
    economics: Mapping[str, Any],
    descriptor: Any,
    snapshot: EffectiveFinanceConfig,
    *,
    baseline_operation_years: int | None = None,
    planning_variables: Mapping[str, Any],
    diags: list[Diagnostic],
) -> None:
    base_field = f"devices.{dev_id}.economics"
    if "energy_tariffs" in economics:
        _cost_fail(diags, f"{base_field}.energy_tariffs", "new_device_forbids_energy_tariffs", None, dev_id)

    currency = snapshot.currency
    currency_dims = dict(dims_of(currency))
    annual_dims = add_dimensions(currency_dims, {_DIM_TIME: -1})

    # 1. 多科目建设费列表 construction[]
    seen_cids: set[str] = set()
    for idx, item in enumerate(economics.get("construction") or []):
        cfield = f"{base_field}.construction[{idx}]"
        item_id = item.get("id")
        if item_id in seen_cids:
            _cost_fail(diags, f"{cfield}.id", "duplicate_construction_item_id", {"id": item_id}, dev_id)
        else:
            seen_cids.add(item_id)

        cat_id = item.get("tax_category")
        cat = snapshot.tax_categories.get(cat_id)
        if cat is None or not isinstance(cat, CapitalTaxCategory):
            _cost_fail(
                diags,
                f"{cfield}.tax_category",
                "construction_requires_capital_category",
                {"tax_category": cat_id},
                dev_id,
            )

        has_nonzero_fixed = False
        if "fixed" in item and item["fixed"] is not None:
            try:
                fixed_m = Money.from_dict(item["fixed"], field=f"{cfield}.fixed")
            except FinanceTripletError as exc:
                _cost_fail(diags, f"{cfield}.fixed", "invalid_money_atom", {"detail": str(exc)}, dev_id)
            else:
                if fixed_m.unit != currency:
                    _cost_fail(
                        diags,
                        f"{cfield}.fixed",
                        "currency_mismatch",
                        {"expected": currency, "actual": fixed_m.unit},
                        dev_id,
                    )
                if fixed_m.value > 0:
                    has_nonzero_fixed = True

        linear_list = item.get("linear") or []
        if not has_nonzero_fixed and not linear_list:
            _cost_fail(diags, cfield, "construction_item_empty", {"id": item_id}, dev_id)

        for lidx, factor in enumerate(linear_list):
            lfield = f"{cfield}.linear[{lidx}]"
            prop_name = factor.get("property")
            prop_spec = descriptor.properties.get(prop_name)
            if prop_spec is None:
                _cost_fail(diags, f"{lfield}.property", "property_unknown", {"property": prop_name}, dev_id)
                continue
            try:
                uc_m = Money.from_dict(factor.get("unit_cost"), field=f"{lfield}.unit_cost")
            except FinanceTripletError as exc:
                _cost_fail(diags, f"{lfield}.unit_cost", "invalid_money_atom", {"detail": str(exc)}, dev_id)
                continue
            if not (uc_m.unit == currency or uc_m.unit.startswith(f"{currency}/")):
                _cost_fail(
                    diags,
                    f"{lfield}.unit_cost",
                    "currency_mismatch",
                    {"expected": currency, "actual": uc_m.unit},
                    dev_id,
                )
                continue
            prod = add_dimensions(dict(dims_of(uc_m.unit)), dict(dims_of(prop_spec.unit)))
            if prod != currency_dims:
                _cost_fail(
                    diags,
                    f"{lfield}.unit_cost",
                    "unit_cost_dimension_mismatch",
                    {"unit_cost": uc_m.unit, "property": prop_name, "property_unit": prop_spec.unit},
                    dev_id,
                )

    # 2. 混合维护费列表 maintenance[]
    seen_mids: set[str] = set()
    for idx, item in enumerate(economics.get("maintenance") or []):
        mfield = f"{base_field}.maintenance[{idx}]"
        item_id = item.get("id")
        if item_id in seen_mids:
            _cost_fail(diags, f"{mfield}.id", "duplicate_maintenance_item_id", {"id": item_id}, dev_id)
        else:
            seen_mids.add(item_id)

        kind = item.get("kind")
        cat_id = item.get("tax_category")
        cat = snapshot.tax_categories.get(cat_id)
        if cat is None:
            _cost_fail(
                diags,
                f"{mfield}.tax_category",
                "tax_category_unknown",
                {"tax_category": cat_id},
                dev_id,
            )
            continue
        if kind in ("annual_constant", "interface_flow") and not isinstance(cat, OperatingTaxCategory):
            _cost_fail(
                diags,
                f"{mfield}.tax_category",
                "maintenance_kind_requires_operating_category",
                {"kind": kind, "tax_category": cat_id},
                dev_id,
            )
            continue
        if isinstance(cat, OperatingTaxCategory) and cat.usage == "energy":
            _cost_fail(
                diags,
                f"{mfield}.tax_category",
                "maintenance_forbids_energy_category",
                {"kind": kind, "tax_category": cat_id, "usage": cat.usage},
                dev_id,
            )
            continue

        if kind == "annual_constant":
            prop_name = item.get("property")
            prop_dims: dict[str, int] = {}
            if prop_name is not None:
                prop_spec = descriptor.properties.get(prop_name)
                if prop_spec is None:
                    _cost_fail(
                        diags,
                        f"{mfield}.property",
                        "property_unknown",
                        {"property": prop_name},
                        dev_id,
                    )
                    continue
                prop_dims = dict(dims_of(prop_spec.unit))
            try:
                uc_m = Money.from_dict(item.get("unit_cost"), field=f"{mfield}.unit_cost")
            except FinanceTripletError as exc:
                _cost_fail(diags, f"{mfield}.unit_cost", "invalid_money_atom", {"detail": str(exc)}, dev_id)
                continue
            if not uc_m.unit.startswith(f"{currency}/"):
                _cost_fail(
                    diags,
                    f"{mfield}.unit_cost",
                    "currency_mismatch",
                    {"expected": currency, "actual": uc_m.unit},
                    dev_id,
                )
                continue
            prod = add_dimensions(dict(dims_of(uc_m.unit)), prop_dims)
            if prod != annual_dims:
                _cost_fail(
                    diags,
                    f"{mfield}.unit_cost",
                    "annual_constant_dimension_mismatch",
                    {"unit_cost": uc_m.unit, "property": prop_name},
                    dev_id,
                )
        elif kind == "annual_series":
            prop_name = item.get("property")
            prop_dims = {}
            if prop_name is not None:
                prop_spec = descriptor.properties.get(prop_name)
                if prop_spec is None:
                    _cost_fail(
                        diags,
                        f"{mfield}.property",
                        "property_unknown",
                        {"property": prop_name},
                        dev_id,
                    )
                    continue
                prop_dims = dict(dims_of(prop_spec.unit))
            schedule = item.get("schedule") or {}
            if not schedule:
                _cost_fail(diags, f"{mfield}.schedule", "schedule_empty", None, dev_id)
                continue
            for yr_key, raw_amt in sorted(schedule.items()):
                sfield = f"{mfield}.schedule.{yr_key}"
                if not isinstance(yr_key, str) or not yr_key.isdigit() or int(yr_key) <= 0:
                    _cost_fail(diags, sfield, "schedule_year_invalid", {"year": yr_key}, dev_id)
                    continue
                if baseline_operation_years is not None and int(yr_key) > baseline_operation_years:
                    _cost_fail(
                        diags,
                        sfield,
                        "schedule_year_exceeds_operation_years",
                        {"year": int(yr_key), "operation_years": baseline_operation_years},
                        dev_id,
                    )
                    continue
                try:
                    amt_m = Money.from_dict(raw_amt, field=sfield)
                except FinanceTripletError as exc:
                    _cost_fail(diags, sfield, "invalid_money_atom", {"detail": str(exc)}, dev_id)
                    continue
                if not (amt_m.unit == currency or amt_m.unit.startswith(f"{currency}/")):
                    _cost_fail(
                        diags,
                        sfield,
                        "currency_mismatch",
                        {"expected": currency, "actual": amt_m.unit},
                        dev_id,
                    )
                    continue
                prod = add_dimensions(dict(dims_of(amt_m.unit)), prop_dims)
                if prod != currency_dims:
                    _cost_fail(
                        diags,
                        sfield,
                        "annual_series_dimension_mismatch",
                        {"unit": amt_m.unit, "property": prop_name},
                        dev_id,
                    )
        elif kind == "interface_flow":
            iface_id = item.get("interface")
            spec = descriptor.interfaces.get(iface_id)
            if spec is None:
                _cost_fail(diags, f"{mfield}.interface", "interface_unknown", {"interface": iface_id}, dev_id)
                continue
            if spec.type not in ("in", "out"):
                _cost_fail(
                    diags,
                    f"{mfield}.interface",
                    "interface_flow_requires_unidirectional_port",
                    {"interface": iface_id, "type": spec.type},
                    dev_id,
                )
                continue
            if not nonnegative_instance_lower_bound(
                spec,
                dev,
                descriptor,
                instance_id=dev_id,
                planning_variables=planning_variables,
            ):
                _cost_fail(
                    diags,
                    f"{mfield}.interface",
                    "interface_flow_requires_nonnegative_port",
                    {"interface": iface_id},
                    dev_id,
                )
                continue
            agg = item.get("aggregation")
            try:
                uc_m = Money.from_dict(item.get("unit_cost"), field=f"{mfield}.unit_cost")
            except FinanceTripletError as exc:
                _cost_fail(diags, f"{mfield}.unit_cost", "invalid_money_atom", {"detail": str(exc)}, dev_id)
                continue
            if not (uc_m.unit == currency or uc_m.unit.startswith(f"{currency}/")):
                _cost_fail(
                    diags,
                    f"{mfield}.unit_cost",
                    "currency_mismatch",
                    {"expected": currency, "actual": uc_m.unit},
                    dev_id,
                )
                continue
            prod = add_dimensions(dict(dims_of(uc_m.unit)), driver_dimensions(spec.unit, agg))
            if prod != currency_dims:
                _cost_fail(
                    diags,
                    f"{mfield}.unit_cost",
                    "interface_flow_dimension_mismatch",
                    {"unit_cost": uc_m.unit, "interface": iface_id, "aggregation": agg},
                    dev_id,
                )


def check_device_economics(
    doc: Mapping[str, Any],
    snapshot: EffectiveFinanceConfig,
    registry: Mapping[str, Any],
    *,
    baseline_resolution: str | None = None,
    baseline_start_year: int | None = None,
    baseline_operation_years: int | None = None,
    package_dir: str | Path | None = None,
    dataset_contents: Mapping[str, Mapping[str, Any]] | None = None,
    diags: list[Diagnostic],
) -> None:
    """校验所有装配设备实例的内聚经济配置 ``devices.<id>.economics``。"""
    devices = doc.get("devices") or {}
    planning_variables = (doc.get("planning") or {}).get("variables") or {}
    for dev_id, dev in sorted(devices.items()):
        if not isinstance(dev, Mapping):
            continue
        economics = dev.get("economics")
        if not economics:
            continue
        descriptor = registry.get(dev_id)
        if descriptor is None:
            continue
        origin = dev.get("asset_origin")
        if origin == "existing":
            _check_existing_economics(
                dev_id,
                dev,
                economics,
                descriptor,
                snapshot,
                baseline_resolution=baseline_resolution,
                baseline_start_year=baseline_start_year,
                baseline_operation_years=baseline_operation_years,
                planning_variables=planning_variables,
                package_dir=package_dir,
                dataset_contents=dataset_contents,
                diags=diags,
            )
        elif origin == "new":
            _check_new_economics(
                dev_id,
                dev,
                economics,
                descriptor,
                snapshot,
                baseline_operation_years=baseline_operation_years,
                planning_variables=planning_variables,
                diags=diags,
            )


__all__ = [
    "add_dimensions",
    "check_device_economics",
    "driver_dimensions",
    "nonnegative_instance_lower_bound",
    "resolve_finance_snapshot",
    "resolve_tariff_aggregation",
]
