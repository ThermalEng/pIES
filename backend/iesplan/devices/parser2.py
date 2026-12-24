"""`ies.device-model` 1.9.0 五阶段统一解析与校验（纯协议入口，不访问数据库）。

校验流程：
1. 顶层结构与已知字段校验（JSON Schema 1.0.0，已退役 ``inputs``）；
2. ``device`` 身份、本地化名称与 ``category`` / ``tier`` / ``tags`` 枚举与去重规则；
3. ``properties`` 标量/单位/值域与五类 ``interfaces`` 载体/单位/引用检查；
4. ``equations`` 变量、符号引用、量纲约简与 ``[t]``/``[t-1]`` 一阶时间索引检查；
5. 可选 ``asset_origin``、``predefined_interfaces``、``economics``（``existing``/``new`` 严格二分、
   量纲公式与单一币种一致性）、``extensions``，以及包内 ``data/*.csv``（与可选未绑定候选种子数据）校验。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal
from functools import lru_cache
from typing import Any

from contracts import public_format

from iesplan.core.diagnostics import SEVERITY_ERROR, Diagnostic, make_diag
from iesplan.core.econ_units import (
    DAY_POINTS,
    DIM_POWER,
    DIM_TIME,
    add_dimensions,
    check_unit_currency_and_dims,
    driver_dimensions,
    parse_money_atom,
    price_repeat_cycle_lengths,
    resolve_tariff_aggregation,
)
from iesplan.core.equation_grammar import (
    EquationSyntaxError,
    check_cycles,
    reference_atoms,
    split_relation,
)
from iesplan.core.pricecsv import is_price_series_csv, parse_price_series_file
from iesplan.core.units import dims_of, normalize_unit
from iesplan.devices.contracts2 import (
    DEVICE_CATEGORIES,
    DEVICE_TIERS,
    INTERFACE_TYPES,
    MAX_TAG_LEN,
    MAX_TAGS,
    SCHEMA_VERSION,
    DeviceInfo,
    DeviceModelDocument,
    EquationRelation,
    Equations,
    EquationVariable,
    InterfaceSpec,
    PropertySpec,
    is_valid_id,
)
from iesplan.devices.datacontract2 import (
    canonicalize_device_data_v2,
    is_device_data_csv,
)

SCHEMA_FILE = "device-model-1.0.0.schema.json"

_ID_PATTERN = re.compile(r"^[a-z0-9]+([._-][a-z0-9]+)*$")
_LOCAL_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_EXT_NS_RE = re.compile(r"^[a-z0-9]+([._-][a-z0-9]+)*$")


class ParseError(Exception):
    """结构无法解释时的解析异常。"""


@lru_cache(maxsize=1)
def _load_schema() -> dict:
    from iesplan.core.schemas import load_contract_schema

    return load_contract_schema(SCHEMA_FILE)


@lru_cache(maxsize=1)
def _schema_validator():
    from jsonschema import Draft202012Validator

    return Draft202012Validator(_load_schema())


def _diag(
    code: str,
    detail: str,
    *,
    file: str,
    field: str | None = None,
    line: int | None = None,
    column: int | None = None,
    expected: object | None = None,
    actual: object | None = None,
    params: dict[str, object] | None = None,
) -> Diagnostic:
    location: dict[str, object] = {"object_type": "device-model"}
    if field is not None:
        location["field"] = field
    if line is not None:
        location["line"] = line
    if column is not None:
        location["column"] = column
    p = {"file": file, "detail": detail, **(params or {})}
    if expected is not None:
        p["expected"] = expected
    if actual is not None:
        p["actual"] = actual
    return make_diag(code, severity=SEVERITY_ERROR, params=p, location=location)


class DeviceModelParseResult:
    """解析结果：要么有完整文档，要么有诊断列表。"""

    __slots__ = ("document", "diagnostics")

    def __init__(
        self,
        document: DeviceModelDocument | None = None,
        diagnostics: list[Diagnostic] | None = None,
    ) -> None:
        self.document = document
        self.diagnostics = list(diagnostics or [])

    @property
    def ok(self) -> bool:
        return self.document is not None and not self.diagnostics

    @property
    def blocking_diags(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity in ("error", "blocking")]


def _is_finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    v = float(value)
    return v == v and v not in (float("inf"), float("-inf"))


def _unit_known(unit: str) -> bool:
    """校验纯单位字段（禁止携带数值前缀，如 '25 °C' 或 '0.35元/kWh'）。"""
    try:
        public_format.parse_public_unit_tokens(unit)
        return True
    except public_format.PublicFormatError:
        return False


def _check_range_bounds(
    minimum: object, maximum: object, file: str, field: str
) -> tuple[float | None, float | None]:
    def _bound(v: object, side: str) -> float | None:
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ParseError(f"{field} valid_range.{side} 必须是有限数值或 null")
        return float(v)

    lo = _bound(minimum, "minimum")
    hi = _bound(maximum, "maximum")
    if lo is not None and hi is not None and lo > hi:
        raise ParseError(f"{field} valid_range.minimum 大于 maximum")
    return lo, hi


def _check_range_bounds_ref(
    minimum: object,
    maximum: object,
    properties: Mapping[str, PropertySpec],
    file: str,
    field: str,
) -> tuple[tuple[float | None, float | None], str | None, str | None]:
    def _bound(v: object, side: str) -> tuple[float | None, str | None]:
        if v is None:
            return None, None
        if isinstance(v, Mapping):
            if set(v) != {"property_ref"}:
                raise ParseError(f"{field} valid_range.{side} 引用形式非法（只允许 property_ref）")
            ref = v["property_ref"]
            if not isinstance(ref, str) or ref not in properties:
                raise ParseError(
                    f"{field} valid_range.{side}.property_ref 必须引用已声明的 property: {ref!r}"
                )
            return None, ref
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ParseError(f"{field} valid_range.{side} 必须是有限数值、null 或 property 引用")
        return float(v), None

    lo, lo_ref = _bound(minimum, "minimum")
    hi, hi_ref = _bound(maximum, "maximum")
    if lo_ref is None and hi_ref is None and lo is not None and hi is not None and lo > hi:
        raise ParseError(f"{field} valid_range.minimum 大于 maximum")
    return (lo, hi), lo_ref, hi_ref


def validate_equations(
    raw_eq: Mapping[str, Any],
    properties: Mapping[str, PropertySpec],
    interfaces: Mapping[str, InterfaceSpec],
    *,
    file: str,
) -> Equations:
    variables_raw = raw_eq.get("variables")
    if not isinstance(variables_raw, Mapping):
        raise ParseError("equations.variables 必须是 mapping")
    relations_raw = raw_eq.get("relations")
    if not isinstance(relations_raw, list):
        raise ParseError("equations.relations 必须是 sequence")

    allowed = set(properties) | set(interfaces) | {"step_duration"}
    var_specs: dict[str, EquationVariable] = {}
    for vid, vraw in variables_raw.items():
        if not isinstance(vid, str) or not _ID_PATTERN.fullmatch(vid):
            raise ParseError(f"equations.variables 变量 ID 非法: {vid!r}")
        if not isinstance(vraw, Mapping):
            raise ParseError(f"equations.variables.{vid} 必须是 mapping")
        unit = vraw.get("unit")
        if not isinstance(unit, str) or not unit.strip():
            raise ParseError(f"equations.variables.{vid} 缺少 unit")
        if not _unit_known(unit.strip()):
            raise ParseError(f"equations.variables.{vid}.unit 无法识别: {unit!r}")
        vrange = None
        lo_ref = hi_ref = None
        if "valid_range" in vraw and vraw.get("valid_range") is not None:
            vr = vraw["valid_range"]
            if not isinstance(vr, Mapping):
                raise ParseError(f"equations.variables.{vid}.valid_range 必须是 mapping")
            vrange, lo_ref, hi_ref = _check_range_bounds_ref(
                vr.get("minimum"), vr.get("maximum"), properties, file, f"equations.variables.{vid}"
            )
        initial_ref = None
        if "initial" in vraw and vraw.get("initial") is not None:
            init = vraw["initial"]
            if not isinstance(init, Mapping):
                raise ParseError(f"equations.variables.{vid}.initial 必须是 mapping")
            if set(init) == {"property_ref"}:
                pref = init["property_ref"]
                if not isinstance(pref, str) or pref not in properties:
                    raise ParseError(
                        f"equations.variables.{vid}.initial.property_ref 必须引用已声明的 property: {pref!r}"
                    )
                initial_ref = pref
            elif set(init) == {"expression"}:
                expression = init["expression"]
                if not isinstance(expression, str) or not expression.strip():
                    raise ParseError(f"equations.variables.{vid}.initial.expression 必须是非空表达式")
                try:
                    names, _offsets = reference_atoms(expression, f"{vid}.initial")
                except EquationSyntaxError as exc:
                    raise ParseError(str(exc)) from exc
                if any(name not in properties for name in names) or "[" in expression or "]" in expression:
                    raise ParseError(
                        f"equations.variables.{vid}.initial.expression 只允许不带时间索引的 properties"
                    )
            else:
                raise ParseError(f"equations.variables.{vid}.initial 只能声明 property_ref 或 expression")
        var_specs[vid] = EquationVariable(
            id=vid,
            unit=unit.strip(),
            valid_range=vrange,
            initial_property_ref=initial_ref,
            initial_expression=init.get("expression") if isinstance(vraw.get("initial"), Mapping) else None,
            minimum_property_ref=lo_ref,
            maximum_property_ref=hi_ref,
        )
        allowed.add(vid)

    relation_ids: set[str] = set()
    parsed_relations: list[EquationRelation] = []
    relation_edges: list[tuple[str, tuple[str, ...]]] = []
    for i, rraw in enumerate(relations_raw):
        if not isinstance(rraw, Mapping):
            raise ParseError(f"equations.relations[{i}] 必须是 mapping")
        rid = rraw.get("id")
        expr = rraw.get("expression")
        if not isinstance(rid, str) or not _ID_PATTERN.fullmatch(rid):
            raise ParseError(f"equations.relations[{i}].id 非法: {rid!r}")
        if rid in relation_ids:
            raise ParseError(f"relation ID 重复: {rid!r}")
        relation_ids.add(rid)
        if not isinstance(expr, str) or not expr.strip():
            raise ParseError(f"relation {rid!r} 缺少 expression")
        try:
            lhs, rhs = split_relation(expr)
            lhs_atoms, _ = reference_atoms(lhs, rid)
            rhs_atoms, _ = reference_atoms(rhs, rid)
            for name in lhs_atoms + rhs_atoms:
                if name not in allowed:
                    raise ParseError(
                        f"relation {rid!r} 引用了未声明的标识符: {name!r}"
                        "（只允许 properties、interfaces、equations.variables）"
                    )
            if len(lhs_atoms) not in (1, 2):
                raise ParseError(f"relation {rid!r} 左侧必须恰好一个或两个变量（当前 {len(lhs_atoms)} 个）")
            relation_edges.append((lhs_atoms[0], rhs_atoms))
        except EquationSyntaxError as exc:
            raise ParseError(str(exc)) from exc
        parsed_relations.append(EquationRelation(id=rid, expression=expr))

    try:
        check_cycles(var_specs, relation_edges)
    except EquationSyntaxError as exc:
        raise ParseError(str(exc)) from exc
    return Equations(variables=var_specs, relations=tuple(parsed_relations))


def _nonneg_interface_default(
    spec: InterfaceSpec,
    properties: Mapping[str, PropertySpec],
) -> bool:
    if spec.minimum_property_ref is None:
        return spec.minimum is not None and spec.minimum >= 0
    prop = properties.get(spec.minimum_property_ref)
    if prop is None:
        return False
    val = prop.value
    return isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0


def _validate_proto_predefined(
    predef_raw: Mapping[str, Any],
    document: DeviceModelDocument,
    *,
    bundled_files: Mapping[str, bytes] | None,
    file: str,
    diags: list[Diagnostic],
) -> None:
    for iid, binding in predef_raw.items():
        fld = f"predefined_interfaces.{iid}"
        spec = document.interfaces.get(iid)
        if spec is None or spec.type != "predefined":
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"{fld}: 端口 {iid!r} 未声明或不是 type: predefined",
                    file=file,
                    field=fld,
                )
            )
            continue
        if not isinstance(binding, Mapping):
            diags.append(_diag("SYS-CFG-001", f"{fld} 必须是 mapping", file=file, field=fld))
            continue
        mode = binding.get("mode")
        if mode == "constant":
            val = binding.get("value")
            if not _is_finite_number(val):
                diags.append(
                    _diag("SYS-CFG-001", f"{fld}.value 必须是有限数值", file=file, field=f"{fld}.value")
                )
                continue
            fval = float(val)
            lo = spec.minimum
            hi = spec.maximum
            if lo is None and spec.minimum_property_ref and spec.minimum_property_ref in document.properties:
                pv = document.properties[spec.minimum_property_ref].value
                if isinstance(pv, (int, float)) and not isinstance(pv, bool):
                    lo = float(pv)
            if hi is None and spec.maximum_property_ref and spec.maximum_property_ref in document.properties:
                pv = document.properties[spec.maximum_property_ref].value
                if isinstance(pv, (int, float)) and not isinstance(pv, bool):
                    hi = float(pv)
            if (lo is not None and fval < lo) or (hi is not None and fval > hi):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{fld}.value={fval} 超出端口值域 [{lo}, {hi}]",
                        file=file,
                        field=f"{fld}.value",
                    )
                )
        elif mode == "data_repeat":
            if "ref" in binding or mode == "data_full":
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{fld}: 设备原型禁止引用数据库 ref 或 data_full",
                        file=file,
                        field=fld,
                    )
                )
                continue
            path_val = binding.get("path")
            if not isinstance(path_val, str) or not path_val:
                diags.append(_diag("SYS-CFG-001", f"{fld}.path 缺失", file=file, field=f"{fld}.path"))
                continue
            if bundled_files is None:
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{fld}.path: 单文件 .device.yaml 不允许外部 CSV 路径"
                        f" {path_val!r}，请打包为 .device.zip",
                        file=file,
                        field=f"{fld}.path",
                    )
                )
                continue
            raw_bytes = bundled_files.get(path_val)
            if raw_bytes is None:
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{fld}.path: .device.zip 中缺少数据文件 {path_val!r}",
                        file=file,
                        field=f"{fld}.path",
                    )
                )
                continue
            if not is_device_data_csv(raw_bytes):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{fld}.path: {path_val!r} 不是有效的 ies.device-data CSV",
                        file=file,
                        field=f"{fld}.path",
                    )
                )
                continue
            col_opt = binding.get("column")
            res = canonicalize_device_data_v2(
                raw_bytes,
                document,
                expected_interfaces=[iid],
                column_bindings={iid: str(col_opt) if col_opt is not None else None},
            )
            if res.meta.source_mode != mode:
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{fld}.path: CSV source_mode={res.meta.source_mode!r} 与绑定 mode={mode!r} 不一致",
                        file=file,
                        field=f"{fld}.path",
                    )
                )
            for cd in res.diagnostics:
                if cd.blocking:
                    diags.append(cd)
        else:
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"{fld}.mode={mode!r} 非法（原型仅允许 constant / data_repeat）",
                    file=file,
                    field=f"{fld}.mode",
                )
            )


def _validate_proto_price_csv(
    path_val: str,
    *,
    field: str,
    bundled_files: Mapping[str, bytes] | None,
    port_unit: str,
    aggregation: str,
    currency: str | None,
    monthly_daily: bool,
    file: str,
    diags: list[Diagnostic],
) -> str | None:
    if bundled_files is None:
        diags.append(
            _diag(
                "SYS-CFG-001",
                f"{field}.path: 单文件 .device.yaml 不允许引用外部价格 CSV"
                f" {path_val!r}，请打包为 .device.zip",
                file=file,
                field=f"{field}.path",
            )
        )
        return currency
    raw_bytes = bundled_files.get(path_val)
    if raw_bytes is None:
        diags.append(
            _diag(
                "SYS-CFG-001",
                f"{field}.path: .device.zip 中缺少价格文件 {path_val!r}",
                file=file,
                field=f"{field}.path",
            )
        )
        return currency
    if not is_price_series_csv(raw_bytes):
        diags.append(
            _diag(
                "SYS-CFG-001",
                f"{field}.path: {path_val!r} 不是有效的 ies.price-series CSV",
                file=file,
                field=f"{field}.path",
            )
        )
        return currency
    parsed, file_diags = parse_price_series_file(raw_bytes)
    if parsed is None or any(d.blocking for d in file_diags):
        diags.extend(
            file_diags or [_diag("SYS-CFG-001", f"{field}.path 价格文件校验失败", file=file, field=field)]
        )
        return currency
    if monthly_daily:
        expected_day = DAY_POINTS.get(parsed.meta.resolution)
        if expected_day != len(parsed.values):
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"{field}.path: monthly_daily 需要完整单日点数 {expected_day}，实际 {len(parsed.values)}",
                    file=file,
                    field=f"{field}.path",
                )
            )
    else:
        allowed = price_repeat_cycle_lengths(parsed.meta.resolution)
        if len(parsed.values) not in allowed:
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"{field}.path: data_repeat 价格序列点数 {len(parsed.values)} 不属于合法周期 {allowed}",
                    file=file,
                    field=f"{field}.path",
                )
            )
    resolved_cur, err = check_unit_currency_and_dims(
        parsed.meta.unit,
        currency=currency,
        extra_dims=driver_dimensions(port_unit, aggregation),
    )
    if err is not None:
        diags.append(
            _diag("SYS-CFG-001", f"{field}.path 价格单位/币种错误 ({err})", file=file, field=f"{field}.path")
        )
    return currency or resolved_cur


def _validate_proto_economics(
    econ: Mapping[str, Any],
    asset_origin: str | None,
    document: DeviceModelDocument,
    *,
    bundled_files: Mapping[str, bytes] | None,
    file: str,
    diags: list[Diagnostic],
) -> None:
    if asset_origin not in ("existing", "new"):
        diags.append(
            _diag(
                "SYS-CFG-001",
                "声明默认 economics 时必须同步声明 asset_origin（existing / new）",
                file=file,
                field="asset_origin",
            )
        )
        return

    currency: str | None = None

    if "price_basis" in econ:
        pb = econ["price_basis"]
        if pb not in ("tax_inclusive", "tax_exclusive"):
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"economics.price_basis 必须为 tax_inclusive 或 tax_exclusive: {pb!r}",
                    file=file,
                    field="economics.price_basis",
                )
            )
    if "quote_region" in econ:
        from iesplan.devices.contracts2 import is_valid_region_code

        qr = econ["quote_region"]
        if not is_valid_region_code(qr):
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"economics.quote_region 须符合 ISO2 或 ISO2-Subregion 且禁止 CUSTOM: {qr!r}",
                    file=file,
                    field="economics.quote_region",
                )
            )

    if asset_origin == "existing":
        for forbidden in ("construction", "maintenance"):
            if forbidden in econ:
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"economics.{forbidden}: existing 资产禁止声明 {forbidden}",
                        file=file,
                        field=f"economics.{forbidden}",
                    )
                )
        tariffs = econ.get("energy_tariffs") or {}
        if not isinstance(tariffs, Mapping):
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    "economics.energy_tariffs 必须是 mapping",
                    file=file,
                    field="economics.energy_tariffs",
                )
            )
            return
        for iid, entry in sorted(tariffs.items()):
            tfield = f"economics.energy_tariffs.{iid}"
            spec = document.interfaces.get(iid)
            if spec is None or spec.type not in ("in", "out"):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{tfield}: 端口 {iid!r} 必须存在且为单向 in/out 端口",
                        file=file,
                        field=tfield,
                    )
                )
                continue
            if not _nonneg_interface_default(spec, document.properties):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{tfield}: energy_tariffs 端口 {iid!r} 流量下界必须非负",
                        file=file,
                        field=tfield,
                    )
                )
                continue
            cat_id = entry.get("tax_category")
            if not isinstance(cat_id, str) or not _LOCAL_ID_RE.fullmatch(cat_id):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{tfield}.tax_category 标识符非法",
                        file=file,
                        field=f"{tfield}.tax_category",
                    )
                )
            agg = resolve_tariff_aggregation(spec.unit, entry.get("aggregation"))
            pricing = entry.get("pricing") or {}
            pkind = pricing.get("kind")
            pfield = f"{tfield}.pricing"
            if pkind == "constant":
                atom = parse_money_atom(pricing.get("value"), allow_negative=True)
                if isinstance(atom, str):
                    diags.append(
                        _diag("SYS-CFG-001", f"{pfield}.value: {atom}", file=file, field=f"{pfield}.value")
                    )
                else:
                    cur_res, err = check_unit_currency_and_dims(
                        atom[1],
                        currency=currency,
                        extra_dims=driver_dimensions(spec.unit, agg),
                    )
                    if err:
                        diags.append(
                            _diag("SYS-CFG-001", f"{pfield}.value: {err}", file=file, field=f"{pfield}.value")
                        )
                    else:
                        currency = currency or cur_res
            elif pkind == "time_series":
                path_val = pricing.get("path")
                if "ref" in pricing or pricing.get("mode") != "data_repeat":
                    diags.append(
                        _diag(
                            "SYS-CFG-001",
                            f"{pfield}: 原型仅允许 mode=data_repeat 与 path，禁止 ref/data_full",
                            file=file,
                            field=pfield,
                        )
                    )
                elif not isinstance(path_val, str) or not path_val.strip():
                    diags.append(
                        _diag(
                            "SYS-CFG-001",
                            f"{pfield}.path: 缺少有效的电价 CSV 路径",
                            file=file,
                            field=f"{pfield}.path",
                        )
                    )
                else:
                    currency = _validate_proto_price_csv(
                        path_val,
                        field=pfield,
                        bundled_files=bundled_files,
                        port_unit=spec.unit,
                        aggregation=agg,
                        currency=currency,
                        monthly_daily=False,
                        file=file,
                        diags=diags,
                    )
            elif pkind == "monthly_daily":
                months = pricing.get("months")
                if not isinstance(months, Mapping):
                    diags.append(
                        _diag(
                            "SYS-CFG-001",
                            f"{pfield}.months: 必须是 1..12 月份映射",
                            file=file,
                            field=f"{pfield}.months",
                        )
                    )
                    continue
                for mk in [str(i) for i in range(1, 13)]:
                    msrc = months.get(mk)
                    if not isinstance(msrc, Mapping) or "ref" in msrc:
                        diags.append(
                            _diag(
                                "SYS-CFG-001",
                                f"{pfield}.months.{mk}: 原型仅允许 path",
                                file=file,
                                field=f"{pfield}.months.{mk}",
                            )
                        )
                        continue
                    mpath = msrc.get("path")
                    if not isinstance(mpath, str) or not mpath.strip():
                        diags.append(
                            _diag(
                                "SYS-CFG-001",
                                f"{pfield}.months.{mk}.path: 缺少有效的电价 CSV 路径",
                                file=file,
                                field=f"{pfield}.months.{mk}.path",
                            )
                        )
                        continue
                    currency = _validate_proto_price_csv(
                        mpath,
                        field=f"{pfield}.months.{mk}",
                        bundled_files=bundled_files,
                        port_unit=spec.unit,
                        aggregation=agg,
                        currency=currency,
                        monthly_daily=True,
                        file=file,
                        diags=diags,
                    )
            elif pkind == "monthly_tiered":
                tiers = pricing.get("tiers") or []
                expected_qty = driver_dimensions(spec.unit, agg)
                prev_up: Decimal | None = None
                prev_unit: str | None = None
                for idx, tier in enumerate(tiers):
                    trf = f"{pfield}.tiers[{idx}]"
                    is_last = idx == len(tiers) - 1
                    up_raw = tier.get("up_to")
                    if is_last and up_raw is not None:
                        diags.append(
                            _diag(
                                "SYS-CFG-001",
                                f"{trf}.up_to: 末档必须为 null",
                                file=file,
                                field=f"{trf}.up_to",
                            )
                        )
                    elif not is_last:
                        if up_raw is None:
                            diags.append(
                                _diag(
                                    "SYS-CFG-001",
                                    f"{trf}.up_to: 非末档必须声明上限",
                                    file=file,
                                    field=f"{trf}.up_to",
                                )
                            )
                        else:
                            up_atom = parse_money_atom(up_raw, allow_negative=False)
                            if isinstance(up_atom, str) or up_atom[0] <= 0:
                                diags.append(
                                    _diag(
                                        "SYS-CFG-001",
                                        f"{trf}.up_to 非法: {up_atom}",
                                        file=file,
                                        field=f"{trf}.up_to",
                                    )
                                )
                            else:
                                u_dims = dict(dims_of(up_atom[1]))
                                u_norm = normalize_unit(up_atom[1])
                                if u_dims != expected_qty:
                                    diags.append(
                                        _diag(
                                            "SYS-CFG-001",
                                            f"{trf}.up_to 量纲不匹配端口累计量",
                                            file=file,
                                            field=f"{trf}.up_to",
                                        )
                                    )
                                elif prev_unit is not None and u_norm != prev_unit:
                                    diags.append(
                                        _diag(
                                            "SYS-CFG-001",
                                            f"{trf}.up_to 单位须与前档一致",
                                            file=file,
                                            field=f"{trf}.up_to",
                                        )
                                    )
                                elif prev_up is not None and up_atom[0] <= prev_up:
                                    diags.append(
                                        _diag(
                                            "SYS-CFG-001",
                                            f"{trf}.up_to 必须严格递增",
                                            file=file,
                                            field=f"{trf}.up_to",
                                        )
                                    )
                                else:
                                    prev_unit = u_norm
                                    prev_up = up_atom[0]
                    pr_atom = parse_money_atom(tier.get("price"), allow_negative=True)
                    if isinstance(pr_atom, str):
                        diags.append(
                            _diag("SYS-CFG-001", f"{trf}.price: {pr_atom}", file=file, field=f"{trf}.price")
                        )
                    else:
                        cur_res, err = check_unit_currency_and_dims(
                            pr_atom[1],
                            currency=currency,
                            extra_dims=expected_qty,
                        )
                        if err:
                            diags.append(
                                _diag("SYS-CFG-001", f"{trf}.price: {err}", file=file, field=f"{trf}.price")
                            )
                        else:
                            currency = currency or cur_res
            mcc = entry.get("max_capacity_charge")
            if mcc is not None:
                mfield = f"{tfield}.max_capacity_charge"
                if dict(dims_of(spec.unit)) != {DIM_POWER: 1}:
                    diags.append(
                        _diag(
                            "SYS-CFG-001",
                            f"{mfield}: 仅功率端口支持 max_capacity_charge",
                            file=file,
                            field=mfield,
                        )
                    )
                raw_mcc_cat = mcc.get("tax_category")
                if raw_mcc_cat is not None and (
                    not isinstance(raw_mcc_cat, str) or not _LOCAL_ID_RE.fullmatch(raw_mcc_cat)
                ):
                    diags.append(
                        _diag(
                            "SYS-CFG-001",
                            f"{mfield}.tax_category 标识符非法",
                            file=file,
                            field=f"{mfield}.tax_category",
                        )
                    )
                rate_atom = parse_money_atom(mcc.get("rate"), allow_negative=False)
                if isinstance(rate_atom, str):
                    diags.append(
                        _diag("SYS-CFG-001", f"{mfield}.rate: {rate_atom}", file=file, field=f"{mfield}.rate")
                    )
                else:
                    cur_res, err = check_unit_currency_and_dims(
                        rate_atom[1],
                        currency=currency,
                        extra_dims={DIM_POWER: 1},
                        require_slash=True,
                    )
                    if err:
                        diags.append(
                            _diag("SYS-CFG-001", f"{mfield}.rate: {err}", file=file, field=f"{mfield}.rate")
                        )
                    else:
                        currency = currency or cur_res
        return

    # asset_origin == "new"
    if "energy_tariffs" in econ:
        diags.append(
            _diag(
                "SYS-CFG-001",
                "economics.energy_tariffs: new 资产禁止声明能源计费",
                file=file,
                field="economics.energy_tariffs",
            )
        )
    seen_cids: set[str] = set()
    for idx, item in enumerate(econ.get("construction") or []):
        cf = f"economics.construction[{idx}]"
        cid = item.get("id")
        if cid in seen_cids:
            diags.append(_diag("SYS-CFG-001", f"{cf}.id 重复: {cid!r}", file=file, field=f"{cf}.id"))
        seen_cids.add(cid)
        has_nonzero_fixed = False
        if item.get("fixed") is not None:
            fixed_atom = parse_money_atom(item["fixed"], allow_negative=False)
            if isinstance(fixed_atom, str):
                diags.append(
                    _diag("SYS-CFG-001", f"{cf}.fixed: {fixed_atom}", file=file, field=f"{cf}.fixed")
                )
            else:
                cur_res, err = check_unit_currency_and_dims(fixed_atom[1], currency=currency)
                if err:
                    diags.append(_diag("SYS-CFG-001", f"{cf}.fixed: {err}", file=file, field=f"{cf}.fixed"))
                else:
                    currency = currency or cur_res
                if fixed_atom[0] > 0:
                    has_nonzero_fixed = True
        linear_list = item.get("linear") or []
        if not has_nonzero_fixed and not linear_list:
            diags.append(_diag("SYS-CFG-001", f"{cf}: fixed 与 linear 不能同时为空/零", file=file, field=cf))
        for lidx, fac in enumerate(linear_list):
            lf = f"{cf}.linear[{lidx}]"
            pname = fac.get("property")
            pspec = document.properties.get(pname)
            if pspec is None:
                diags.append(
                    _diag(
                        "SYS-CFG-001", f"{lf}.property 未知属性: {pname!r}", file=file, field=f"{lf}.property"
                    )
                )
                continue
            uc_atom = parse_money_atom(fac.get("unit_cost"), allow_negative=False)
            if isinstance(uc_atom, str):
                diags.append(
                    _diag("SYS-CFG-001", f"{lf}.unit_cost: {uc_atom}", file=file, field=f"{lf}.unit_cost")
                )
                continue
            cur_res, err = check_unit_currency_and_dims(
                uc_atom[1],
                currency=currency,
                extra_dims=dict(dims_of(pspec.unit)),
            )
            if err:
                diags.append(
                    _diag("SYS-CFG-001", f"{lf}.unit_cost: {err}", file=file, field=f"{lf}.unit_cost")
                )
            else:
                currency = currency or cur_res

    seen_mids: set[str] = set()
    for idx, item in enumerate(econ.get("maintenance") or []):
        mf = f"economics.maintenance[{idx}]"
        mid = item.get("id")
        if mid in seen_mids:
            diags.append(_diag("SYS-CFG-001", f"{mf}.id 重复: {mid!r}", file=file, field=f"{mf}.id"))
        seen_mids.add(mid)
        kind = item.get("kind")
        if kind == "annual_constant":
            prop_dims: dict[str, int] = {}
            if item.get("property") is not None:
                pspec = document.properties.get(item["property"])
                if pspec is None:
                    diags.append(
                        _diag("SYS-CFG-001", f"{mf}.property 未知属性", file=file, field=f"{mf}.property")
                    )
                    continue
                prop_dims = dict(dims_of(pspec.unit))
            uc_atom = parse_money_atom(item.get("unit_cost"), allow_negative=False)
            if isinstance(uc_atom, str):
                diags.append(
                    _diag("SYS-CFG-001", f"{mf}.unit_cost: {uc_atom}", file=file, field=f"{mf}.unit_cost")
                )
                continue
            cur_res = currency
            if cur_res is None:
                from iesplan.core.econ_units import extract_currency

                cur_res = extract_currency(uc_atom[1])
            if cur_res is None:
                diags.append(
                    _diag("SYS-CFG-001", f"{mf}.unit_cost 缺少币种", file=file, field=f"{mf}.unit_cost")
                )
                continue
            expected_annual = add_dimensions(dict(dims_of(cur_res)), {DIM_TIME: -1})
            _, err = check_unit_currency_and_dims(
                uc_atom[1],
                currency=currency,
                extra_dims=prop_dims,
                expected_dims=expected_annual,
                require_slash=True,
            )
            if err:
                diags.append(
                    _diag("SYS-CFG-001", f"{mf}.unit_cost: {err}", file=file, field=f"{mf}.unit_cost")
                )
            else:
                currency = currency or cur_res
        elif kind == "annual_series":
            prop_dims = {}
            if item.get("property") is not None:
                pspec = document.properties.get(item["property"])
                if pspec is None:
                    diags.append(
                        _diag("SYS-CFG-001", f"{mf}.property 未知属性", file=file, field=f"{mf}.property")
                    )
                    continue
                prop_dims = dict(dims_of(pspec.unit))
            for yr, raw_amt in sorted((item.get("schedule") or {}).items()):
                sf = f"{mf}.schedule.{yr}"
                amt_atom = parse_money_atom(raw_amt, allow_negative=False)
                if isinstance(amt_atom, str):
                    diags.append(_diag("SYS-CFG-001", f"{sf}: {amt_atom}", file=file, field=sf))
                    continue
                cur_res, err = check_unit_currency_and_dims(
                    amt_atom[1],
                    currency=currency,
                    extra_dims=prop_dims,
                )
                if err:
                    diags.append(_diag("SYS-CFG-001", f"{sf}: {err}", file=file, field=sf))
                else:
                    currency = currency or cur_res
        elif kind == "interface_flow":
            iid = item.get("interface")
            spec = document.interfaces.get(iid)
            if spec is None or spec.type not in ("in", "out"):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{mf}.interface 必须为本设备单向 in/out 端口",
                        file=file,
                        field=f"{mf}.interface",
                    )
                )
                continue
            if not _nonneg_interface_default(spec, document.properties):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"{mf}.interface 端口流量下界必须非负",
                        file=file,
                        field=f"{mf}.interface",
                    )
                )
                continue
            uc_atom = parse_money_atom(item.get("unit_cost"), allow_negative=False)
            if isinstance(uc_atom, str):
                diags.append(
                    _diag("SYS-CFG-001", f"{mf}.unit_cost: {uc_atom}", file=file, field=f"{mf}.unit_cost")
                )
                continue
            cur_res, err = check_unit_currency_and_dims(
                uc_atom[1],
                currency=currency,
                extra_dims=driver_dimensions(spec.unit, item.get("aggregation")),
            )
            if err:
                diags.append(
                    _diag("SYS-CFG-001", f"{mf}.unit_cost: {err}", file=file, field=f"{mf}.unit_cost")
                )
            else:
                currency = currency or cur_res


def _validate_all_bundled_csvs(
    bundled_files: Mapping[str, bytes] | None,
    *,
    file: str,
    diags: list[Diagnostic],
) -> None:
    """校验包内全部 data/*.csv（含未默认绑定的候选种子数据），确保统一通过 CSV 契约检查。"""
    if not bundled_files:
        return
    for rel_path, raw_bytes in sorted(bundled_files.items()):
        if is_device_data_csv(raw_bytes):
            res = canonicalize_device_data_v2(raw_bytes)
            for cd in res.diagnostics:
                if cd.blocking:
                    diags.append(
                        _diag(
                            cd.code,
                            f"{rel_path}: {cd.params}",
                            file=file,
                            field=rel_path,
                        )
                    )
        elif is_price_series_csv(raw_bytes):
            parsed, pdiags = parse_price_series_file(raw_bytes)
            for pd in pdiags:
                if pd.blocking:
                    diags.append(_diag(pd.code, f"{rel_path}: {pd.params}", file=file, field=rel_path))
            if parsed is not None:
                allowed = price_repeat_cycle_lengths(parsed.meta.resolution)
                if len(parsed.values) not in allowed:
                    diags.append(
                        _diag(
                            "SYS-CFG-001",
                            f"{rel_path}: 种子价格曲线点数 {len(parsed.values)} 不属于合法周期 {allowed}",
                            file=file,
                            field=rel_path,
                        )
                    )
        else:
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"{rel_path}: 无法识别的 CSV schema（仅允许 ies.device-data 或 ies.price-series）",
                    file=file,
                    field=rel_path,
                )
            )


def parse_device_model_v2(
    raw: Mapping[str, Any],
    *,
    file: str = "",
    bundled_files: Mapping[str, bytes] | None = None,
) -> DeviceModelParseResult:
    """五阶段校验 1.9.0 自包含设备原型 → 不可变 ``DeviceModelDocument``。"""
    file = file or "<device-model>"
    diags: list[Diagnostic] = []

    # ---- 阶段 1: JSON Schema ----
    try:
        errors = sorted(_schema_validator().iter_errors(dict(raw)), key=lambda e: list(e.path))
    except ImportError:  # pragma: no cover
        diags.append(_diag("SYS-CFG-001", "jsonschema 依赖缺失", file=file))
        return DeviceModelParseResult(document=None, diagnostics=diags)
    if errors:
        for exc in errors[:20]:
            path = ".".join(str(p) for p in exc.absolute_path)
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    exc.message,
                    file=file,
                    field=path or None,
                    expected=None if exc.validator_value is None else exc.validator_value,
                    actual=exc.instance,
                )
            )

    # ---- 阶段 2: device 元数据 ----
    device_raw = raw.get("device") or {}
    if not isinstance(device_raw, Mapping):
        diags.append(_diag("SYS-CFG-001", "device 必须是 mapping", file=file, field="device"))
        device_raw = {}
    d_id = device_raw.get("id") or ""
    if not is_valid_id(d_id):
        diags.append(
            _diag(
                "SYS-CFG-001",
                f"device.id 非法: {d_id!r}",
                file=file,
                field="device.id",
                expected="小写命名空间 ID",
                actual=d_id,
            )
        )
    names_raw = device_raw.get("names")
    names: dict[str, str] = {}
    if isinstance(names_raw, Mapping):
        for k, v in names_raw.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                names[k] = v.strip()
        if not names:
            diags.append(
                _diag(
                    "SYS-CFG-001", "device.names 至少提供一个非空本地化名称", file=file, field="device.names"
                )
            )
    else:
        diags.append(_diag("SYS-CFG-001", "device.names 必须是 mapping", file=file, field="device.names"))

    category = device_raw.get("category")
    if not isinstance(category, str) or category not in DEVICE_CATEGORIES:
        diags.append(
            _diag(
                "SYS-CFG-001",
                f"device.category 必须是 {DEVICE_CATEGORIES} 之一",
                file=file,
                field="device.category",
                expected=DEVICE_CATEGORIES,
                actual=category,
            )
        )
        category = "conversion"

    tier = device_raw.get("tier")
    if tier is None:
        tier = "generic"
    elif not isinstance(tier, str) or tier not in DEVICE_TIERS:
        diags.append(
            _diag(
                "SYS-CFG-001",
                f"device.tier 必须是 {DEVICE_TIERS} 之一",
                file=file,
                field="device.tier",
                expected=DEVICE_TIERS,
                actual=tier,
            )
        )
        tier = "generic"

    tags: list[str] = []
    seen_tags: set[str] = set()
    raw_tags = device_raw.get("tags")
    if raw_tags is not None:
        if not isinstance(raw_tags, list):
            diags.append(_diag("SYS-CFG-001", "device.tags 必须是列表", file=file, field="device.tags"))
        else:
            if len(raw_tags) > MAX_TAGS:
                diags.append(
                    _diag("SYS-CFG-001", f"device.tags 最多 {MAX_TAGS} 项", file=file, field="device.tags")
                )
            for idx, item in enumerate(raw_tags):
                if not isinstance(item, str) or not item.strip() or len(item.strip()) > MAX_TAG_LEN:
                    diags.append(
                        _diag(
                            "SYS-CFG-001",
                            f"device.tags[{idx}] 必须为 1..{MAX_TAG_LEN} 字符的非空字符串",
                            file=file,
                            field=f"device.tags[{idx}]",
                        )
                    )
                    continue
                cleaned = item.strip()
                if cleaned in seen_tags:
                    diags.append(
                        _diag(
                            "SYS-CFG-001",
                            f"device.tags 存在重复标签 {cleaned!r}",
                            file=file,
                            field=f"device.tags[{idx}]",
                        )
                    )
                    continue
                seen_tags.add(cleaned)
                tags.append(cleaned)

    # ---- 阶段 3: properties & interfaces ----
    props_raw = raw.get("properties") or {}
    properties: dict[str, PropertySpec] = {}
    if not isinstance(props_raw, Mapping):
        diags.append(_diag("SYS-CFG-001", "properties 必须是 mapping", file=file, field="properties"))
        props_raw = {}
    for pid, praw in props_raw.items():
        fld = f"properties.{pid}"
        if not isinstance(pid, str) or not _ID_PATTERN.fullmatch(pid):
            diags.append(_diag("SYS-CFG-001", f"property ID 非法: {pid!r}", file=file, field=fld))
            continue
        if not isinstance(praw, Mapping):
            diags.append(_diag("SYS-CFG-001", f"properties.{pid} 必须是 mapping", file=file, field=fld))
            continue
        value = praw.get("value")
        if isinstance(value, (bool, str)) or (isinstance(value, (int, float)) and _is_finite_number(value)):
            pass
        else:
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"properties.{pid}.value 必须是有限 JSON 标量",
                    file=file,
                    field=f"{fld}.value",
                    actual=value,
                )
            )
            continue
        unit = praw.get("unit")
        if not isinstance(unit, str) or not unit.strip():
            diags.append(_diag("SYS-CFG-001", f"properties.{pid}.unit 缺失", file=file, field=f"{fld}.unit"))
            continue
        if not _unit_known(unit.strip()):
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"properties.{pid}.unit 无法识别: {unit!r}",
                    file=file,
                    field=f"{fld}.unit",
                    actual=unit,
                )
            )
            continue
        vrange = None
        vr = praw.get("valid_range")
        if vr is not None:
            if not isinstance(vr, Mapping):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"properties.{pid}.valid_range 必须是 mapping",
                        file=file,
                        field=f"{fld}.valid_range",
                    )
                )
            else:
                try:
                    vrange = _check_range_bounds(vr.get("minimum"), vr.get("maximum"), file, fld)
                except ParseError as exc:
                    diags.append(_diag("SYS-CFG-001", str(exc), file=file, field=f"{fld}.valid_range"))
        properties[pid] = PropertySpec(
            id=pid,
            value=value,
            unit=unit.strip(),
            valid_range=vrange,
            engineering_semantics=praw.get("engineering_semantics"),
        )

    ifaces_raw = raw.get("interfaces") or {}
    interfaces: dict[str, InterfaceSpec] = {}
    if not isinstance(ifaces_raw, Mapping):
        diags.append(_diag("SYS-CFG-001", "interfaces 必须是 mapping", file=file, field="interfaces"))
        ifaces_raw = {}
    for iid, iraw in ifaces_raw.items():
        fld = f"interfaces.{iid}"
        if not isinstance(iid, str) or not _ID_PATTERN.fullmatch(iid):
            diags.append(_diag("SYS-CFG-001", f"interface ID 非法: {iid!r}", file=file, field=fld))
            continue
        if not isinstance(iraw, Mapping):
            diags.append(_diag("SYS-CFG-001", f"interfaces.{iid} 必须是 mapping", file=file, field=fld))
            continue
        type_ = iraw.get("type") or "blind"
        if type_ not in INTERFACE_TYPES:
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"interfaces.{iid}.type 必须是 {INTERFACE_TYPES} 之一",
                    file=file,
                    field=f"{fld}.type",
                    expected=INTERFACE_TYPES,
                    actual=type_,
                )
            )
            continue
        carrier = iraw.get("carrier")
        if not isinstance(carrier, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", carrier):
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"interfaces.{iid}.carrier 非法: {carrier!r}",
                    file=file,
                    field=f"{fld}.carrier",
                )
            )
            continue
        unit = iraw.get("unit")
        if not isinstance(unit, str) or not unit.strip():
            diags.append(_diag("SYS-CFG-001", f"interfaces.{iid}.unit 缺失", file=file, field=f"{fld}.unit"))
            continue
        if not _unit_known(unit.strip()):
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"interfaces.{iid}.unit 无法识别: {unit!r}",
                    file=file,
                    field=f"{fld}.unit",
                    actual=unit,
                )
            )
            continue
        vr = iraw.get("valid_range")
        if not isinstance(vr, Mapping):
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"interfaces.{iid}.valid_range 必须是 mapping",
                    file=file,
                    field=f"{fld}.valid_range",
                )
            )
            continue
        try:
            vrange, lo_ref, hi_ref = _check_range_bounds_ref(
                vr.get("minimum"), vr.get("maximum"), properties, file, fld
            )
        except ParseError as exc:
            diags.append(_diag("SYS-CFG-001", str(exc), file=file, field=f"{fld}.valid_range"))
            continue
        if any(k in iraw for k in ("source", "mode", "value", "data_ref", "target_type")):
            diags.append(
                _diag(
                    "SYS-CFG-001",
                    f"interfaces.{iid} 禁止声明 source/mode/value/data_ref/target_type",
                    file=file,
                    field=f"{fld}.source",
                )
            )
            continue
        interfaces[iid] = InterfaceSpec(
            id=iid,
            type=type_,
            carrier=carrier,
            unit=unit.strip(),
            valid_range=vrange,
            minimum_property_ref=lo_ref,
            maximum_property_ref=hi_ref,
            engineering_semantics=iraw.get("engineering_semantics"),
        )

    # ---- 阶段 4: equations ----
    equations_raw = raw.get("equations")
    equations: Equations = Equations()
    if not isinstance(equations_raw, Mapping):
        diags.append(_diag("SYS-CFG-001", "equations 必须是 mapping", file=file, field="equations"))
    else:
        try:
            equations = validate_equations(equations_raw, properties, interfaces, file=file)
        except ParseError as exc:
            diags.append(_diag("SYS-CFG-001", str(exc), file=file, field="equations"))

    # ---- 阶段 5: asset_origin / predefined_interfaces / economics / extensions / bundled CSV ----
    raw_asset_origin = raw.get("asset_origin")
    if raw_asset_origin is not None and raw_asset_origin not in ("existing", "new"):
        diags.append(
            _diag(
                "SYS-CFG-001",
                f"asset_origin 非法: {raw_asset_origin!r}",
                file=file,
                field="asset_origin",
            )
        )
        raw_asset_origin = None
    asset_origin = raw_asset_origin if raw_asset_origin in ("existing", "new") else "new"

    predef_raw = raw.get("predefined_interfaces") or {}
    if not isinstance(predef_raw, Mapping):
        diags.append(
            _diag(
                "SYS-CFG-001",
                "predefined_interfaces 必须是 mapping",
                file=file,
                field="predefined_interfaces",
            )
        )
        predef_raw = {}

    econ_raw = raw.get("economics") or {}
    if not isinstance(econ_raw, Mapping):
        diags.append(_diag("SYS-CFG-001", "economics 必须是 mapping", file=file, field="economics"))
        econ_raw = {}

    reg_econ_raw = raw.get("regional_economics") or {}
    if not isinstance(reg_econ_raw, Mapping):
        diags.append(
            _diag(
                "SYS-CFG-001",
                "regional_economics 必须是 mapping",
                file=file,
                field="regional_economics",
            )
        )
        reg_econ_raw = {}
    if econ_raw and reg_econ_raw:
        diags.append(
            _diag(
                "SYS-CFG-001",
                "economics 与 regional_economics 互斥，请仅声明其中一种",
                file=file,
                field="regional_economics",
            )
        )

    ext_raw = raw.get("extensions") or {}
    if not isinstance(ext_raw, Mapping):
        diags.append(_diag("SYS-CFG-001", "extensions 必须是 mapping", file=file, field="extensions"))
        ext_raw = {}
    else:
        for ns in ext_raw:
            if not isinstance(ns, str) or not _EXT_NS_RE.fullmatch(ns):
                diags.append(
                    _diag(
                        "SYS-CFG-001", f"extensions 命名空间非法: {ns!r}", file=file, field=f"extensions.{ns}"
                    )
                )

    candidate_doc = DeviceModelDocument(
        schema_version=SCHEMA_VERSION,
        device=DeviceInfo(
            id=d_id,
            names=names,
            category=category,
            tier=tier,
            tags=tuple(tags),
        ),
        properties=properties,
        interfaces=interfaces,
        equations=equations,
        asset_origin=asset_origin,
        predefined_interfaces=predef_raw,
        economics=econ_raw,
        regional_economics=reg_econ_raw,
        extensions=ext_raw,
    )

    if predef_raw:
        _validate_proto_predefined(
            predef_raw,
            candidate_doc,
            bundled_files=bundled_files,
            file=file,
            diags=diags,
        )
    if econ_raw:
        _validate_proto_economics(
            econ_raw,
            raw_asset_origin,
            candidate_doc,
            bundled_files=bundled_files,
            file=file,
            diags=diags,
        )
    if reg_econ_raw:
        from iesplan.devices.contracts2 import is_valid_region_code

        for r_code, r_block in reg_econ_raw.items():
            if not is_valid_region_code(r_code):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"regional_economics 键 {r_code!r} 须符合 ISO2 或 ISO2-Subregion 且禁止 CUSTOM",
                        file=file,
                        field=f"regional_economics.{r_code}",
                    )
                )
                continue
            if not isinstance(r_block, Mapping):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"regional_economics.{r_code} 必须是 mapping",
                        file=file,
                        field=f"regional_economics.{r_code}",
                    )
                )
                continue
            if "quote_region" in r_block:
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"regional_economics.{r_code} 禁止重复嵌套 quote_region",
                        file=file,
                        field=f"regional_economics.{r_code}.quote_region",
                    )
                )
            if r_block.get("price_basis") not in ("tax_inclusive", "tax_exclusive"):
                diags.append(
                    _diag(
                        "SYS-CFG-001",
                        f"regional_economics.{r_code}.price_basis 必填且须为 tax_inclusive 或 tax_exclusive",
                        file=file,
                        field=f"regional_economics.{r_code}.price_basis",
                    )
                )
            _validate_proto_economics(
                r_block,
                raw_asset_origin,
                candidate_doc,
                bundled_files=bundled_files,
                file=file,
                diags=diags,
            )
    _validate_all_bundled_csvs(bundled_files, file=file, diags=diags)

    if diags:
        return DeviceModelParseResult(document=None, diagnostics=diags)
    return DeviceModelParseResult(document=candidate_doc, diagnostics=[])


__all__ = [
    "SCHEMA_FILE",
    "DeviceModelParseResult",
    "ParseError",
    "parse_device_model_v2",
    "validate_equations",
]
