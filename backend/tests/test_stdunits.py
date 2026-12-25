"""单位标准化内核测试(审查意见第 0 条;方案 01)。

覆盖:
- §3.3 解析示例表全量(parse_quantity / parse_unit_string);
- 转换 API:normalize_unit / to_si / from_si / dims_of / unit_meta /
  assert_same_dims / convert / Quantity(§4.2);
- 边界:千分位/科学计数/中文乘数/context 兜底/复合连乘/大小写/别名冲突;
- 非法输入:坏数字/空串/括号/嵌套除法/仿射进复合/未注册单位/USD 折算/
  跨量纲换算。

纯 pytest,无数据库。说明:§3.3 表中 "30 C" 行结果列与说明列冲突(说明列注明
"宽松化:独立 C 允许"),按说明列实现——独立温度单位允许解析,进入复合拒绝。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from iesplan.core import units as base_units
from iesplan.core.unitparse import parse_number, parse_unit_string
from iesplan.core.units import (
    AFFINE_UNITS,
    ALIAS_MAP,
    MULTIPLIERS,
    UNITS,
    Quantity,
    UnitError,
    UnitParseError,
    assert_same_dims,
    convert,
    dims_of,
    format_value,
    from_si,
    is_known_unit,
    normalize_unit,
    si_unit_of,
    to_si,
    unit_meta,
)

approx = pytest.approx


# ---------------------------------------------------------------------------
# 数值词法边界(千分位/科学计数/中文乘数/符号)
# ---------------------------------------------------------------------------
class TestNumberLexing:
    def test_multipliers_table(self):
        assert MULTIPLIERS == {"百": 1e2, "千": 1e3, "万": 1e4, "亿": 1e8}

    def test_parse_number(self):
        assert parse_number("1,000") == 1000
        assert parse_number("1,000,000") == 1_000_000
        assert parse_number("1,000.5") == approx(1000.5)
        assert parse_number("1.5万") == 15000
        assert parse_number("2万") == 20000
        assert parse_number("2e3") == 2000
        assert parse_number("1.5E-2") == approx(0.015)
        assert parse_number("-0.5") == -0.5
        assert parse_number("+5") == 5


# ---------------------------------------------------------------------------
# parse_unit_string / si_unit_of
# ---------------------------------------------------------------------------
class TestParseUnitString:
    @pytest.mark.parametrize(
        ("s", "canonical", "factor"),
        [
            ("kWp", "kW", 1e3),
            ("元/kWh", "CNY/kWh", 1 / 3.6e6),
            ("CNY/kW·月", "CNY/kW·月", 1 / (1e3 * 2.592e6)),
            ("CNY/kW*月", "CNY/kW·月", 1 / (1e3 * 2.592e6)),  # * 连乘归一为 ·
            ("tCO2/万m³", "tCO2/万m³", 1e3 / 1e4),
            ("千m³", "千m³", 1e3),
            ("KWH", "kWh", 3.6e6),
            ("℃", "C", 1.0),
            ("%", "%", 0.01),
            ("-", "-", 1.0),
            ("kg/kWh", "kg/kWh", 1 / 3.6e6),
            ("kJ/m³", "kJ/m³", 1e3),
            ("W/m²", "W/m²", 1.0),
            ("月", "月", 2_592_000.0),
            ("d", "d", 86400.0),
            ("a", "a", 8760 * 3600.0),
            ("CNY/m³", "CNY/m³", 1.0),
            ("元/kWh", "CNY/kWh", 1 / 3.6e6),
            ("万m³", "万m³", 1e4),
            ("无量纲", "-", 1.0),
        ],
    )
    def test_canonical_and_factor(self, s, canonical, factor):
        assert parse_unit_string(s) == (canonical, approx(factor))

    @pytest.mark.parametrize(
        ("s", "si_unit"),
        [
            ("kW", "W"),
            ("MWh", "J"),
            ("CNY/kWh", "CNY/J"),
            ("CNY/kW·月", "CNY/(W·s)"),
            ("tCO2/万m³", "kg/m³"),
            ("tCO2/MWh", "kg/J"),
            ("W/m²", "W/m²"),
            ("C", "K"),
            ("%", "1"),
            ("-", "1"),
            ("kV", "V"),
            ("月", "s"),
            # 连续除法归一后分母多 token → SI 展示带括号(与 · 连乘同语义)
            ("CNY/kW/a", "CNY/(W·s)"),
            ("CNY/kWh/a", "CNY/(J·s)"),
        ],
    )
    def test_si_unit(self, s, si_unit):
        assert si_unit_of(parse_unit_string(s)[0]) == si_unit

    @pytest.mark.parametrize(
        "s",
        [
            "CNY/(kWh·h)",  # 括号仍拒绝(01 §3.1 禁止括号)
            "CNY/kWh/",
            "/kWh",
            "kWh·",
            "·kWh",
            "kW··h",
            "bogus",
            "0.5 万",  # 单位串不允许数值
        ],
    )
    def test_parse_unit_string_errors(self, s):
        with pytest.raises(UnitParseError):
            parse_unit_string(s)

    @pytest.mark.parametrize(
        ("s", "canonical", "factor"),
        [
            # 连续除法合法化并归一: a/b/c == a/(b·c) == a/b·c (A/(B·C) 系数)
            ("kW/kWh/h", "kW/kWh·h", 1e3 / (3.6e6 * 3600)),
            ("CNY/kW/a", "CNY/kW·a", 1 / (1e3 * 8760 * 3600)),
            ("CNY/kWh/a", "CNY/kWh·a", 1 / (3.6e6 * 8760 * 3600)),
            ("tCO2/万m³/s", "tCO2/万m³·s", 1e3 / 1e4 / 1.0),
        ],
    )
    def test_consecutive_division_canonical(self, s, canonical, factor):
        assert parse_unit_string(s) == (canonical, approx(factor))

    def test_affine_in_compound_rejected(self):
        with pytest.raises(UnitParseError) as ei:
            parse_unit_string("C/kW")
        assert ei.value.code == "PARAM-UNIT-001"
        with pytest.raises(UnitParseError):
            parse_unit_string("kW·C")

    def test_standalone_affine_allowed(self):
        assert parse_unit_string("C")[0] == "C"
        assert parse_unit_string("F")[0] == "F"

    def test_overlong_unit_rejected(self):
        with pytest.raises(UnitParseError):
            parse_unit_string("kWh·" * 30)


# ---------------------------------------------------------------------------
# normalize_unit(§4.2)
# ---------------------------------------------------------------------------
class TestNormalizeUnit:
    @pytest.mark.parametrize(
        ("s", "expected"),
        [
            ("kWp", "kW"),
            ("kWp ", "kW"),
            ("MWp", "MW"),
            ("元/kWh", "CNY/kWh"),
            ("℃", "C"),
            ("°C", "C"),
            ("0.35元/kWh", "CNY/kWh"),
            ("25 ℃", "C"),
            ("KWH", "kWh"),
            ("kwh", "kWh"),
            ("tCO2/万m³", "tCO2/万m³"),
            ("kgco2", "kgCO2"),
            ("千克二氧化碳", "kgCO2"),
            ("kgCO₂", "kgCO2"),
            ("kgCO2e", "kgCO2"),
            ("CNY/kW·月", "CNY/kW·月"),
            ("度", "kWh"),  # 别名冲突先注册者优先(能量语义)
            ("1", "-"),
            ("无量纲", "-"),
            ("%", "%"),
            ("千克", "kg"),
            ("千克/kWh", "kg/kWh"),
            ("摄氏度", "C"),
        ],
    )
    def test_normalize(self, s, expected):
        assert normalize_unit(s) == expected

    @pytest.mark.parametrize(
        "s",
        ["", "bogus", "1000", "kW//h", "0.35", "kWp kWh"],
    )
    def test_normalize_errors(self, s):
        with pytest.raises(UnitError) as ei:
            normalize_unit(s)
        assert ei.value.code == "PARAM-UNIT-002"

    def test_normalize_is_idempotent(self):
        for s in ("kW", "CNY/kWh", "tCO2/万m³", "C", "%", "CNY/kW·月"):
            assert normalize_unit(normalize_unit(s)) == normalize_unit(s)


# ---------------------------------------------------------------------------
# to_si / from_si(§4.2,计算边界唯一换算入口)
# ---------------------------------------------------------------------------
class TestToSiFromSi:
    @pytest.mark.parametrize(
        ("value", "unit", "si"),
        [
            (1000, "kW", 1e6),
            (40, "CNY/kW·月", 40 / (1e3 * 2.592e6)),
            (25, "C", 298.15),
            (10, "%", 0.1),
            (2, "tCO2/万m³", 0.2),
            (1, "kgCO2", 1.0),
            (1, "MWh", 3.6e9),
            (1, "d", 86400.0),
            (1, "月", 2_592_000.0),
            (1, "kWh", 3.6e6),
            (0.581, "tCO2/MWh", 0.581 * 1e3 / 3.6e9),
            (3, "元/kWh", 3 / 3.6e6),
            (0.5, "kg/kWh", 0.5 / 3.6e6),
            (1, "V", 1.0),
            (2, "kV", 2000.0),
            (1, "m³", 1.0),
            (1, "kWp", 1e3),
            (30, "C", 303.15),
        ],
    )
    def test_to_si(self, value, unit, si):
        assert to_si(value, unit) == approx(si)

    def test_from_si_round_trip(self):
        for value, unit in ((1000, "kW"), (40, "CNY/kW·月"), (2, "tCO2/万m³"), (1, "MWh"), (3, "元/kWh")):
            assert from_si(to_si(value, unit), unit) == approx(value)

    def test_from_si_affine(self):
        assert from_si(298.15, "C") == approx(25.0)
        assert from_si(77.0 * 5 / 9 + 459.67 * 5 / 9, "F") == approx(77.0)

    def test_usd_conversion_rejected(self):
        for fn in (lambda: to_si(1, "USD"), lambda: from_si(1, "USD"), lambda: convert(1, "CNY", "USD")):
            with pytest.raises(UnitError) as ei:
                fn()
            assert ei.value.code == "PARAM-UNIT-002"

    def test_composite_usd_conversion_rejected(self):
        """复合单位含非固定汇率币种也拒绝折算(codex 二次审核 Medium-7)。"""
        for unit in ("USD/kWh", "USD/kW·月", "USD·h", "CNY/USD"):
            with pytest.raises(UnitError):
                to_si(1, unit)
            with pytest.raises(UnitError):
                from_si(1, unit)

    def test_to_si_unknown_unit(self):
        with pytest.raises(UnitError):
            to_si(1, "bogus")


# ---------------------------------------------------------------------------
# dims_of / assert_same_dims(§4.2,替换 config.py 精确查表)
# ---------------------------------------------------------------------------
class TestDims:
    @pytest.mark.parametrize(
        ("unit", "dims"),
        [
            ("kW", {"power": 1}),
            ("kW/kW", {}),
            ("kW/kW/h", {"time": -1}),
            ("kWh", {"energy": 1}),
            ("CNY/kWh", {"currency": 1, "energy": -1}),
            ("CNY/kW", {"currency": 1, "power": -1}),
            ("CNY/kW·月", {"currency": 1, "power": -1, "time": -1}),
            ("tCO2/万m³", {"mass": 1, "volume": -1}),
            ("tCO2/MWh", {"mass": 1, "energy": -1}),
            ("kgCO2/kWh", {"mass": 1, "energy": -1}),
            ("kgCO2/m³", {"mass": 1, "volume": -1}),
            ("kg/kWh", {"mass": 1, "energy": -1}),
            ("kJ/m³", {"energy": 1, "volume": -1}),
            ("W/m²", {"power": 1, "area": -1}),
            ("kV", {"voltage": 1}),
            ("C", {"temperature": 1}),
            ("%", {}),
            ("-", {}),
            ("月", {"time": 1}),
            ("s", {"time": 1}),
            ("a", {"time": 1}),
            ("CNY/m³", {"currency": 1, "volume": -1}),
            ("度", {"energy": 1}),  # 别名冲突:度 → kWh(能量)
            ("kWp", {"power": 1}),
            ("万m³", {"volume": 1}),
        ],
    )
    def test_dims_of(self, unit, dims):
        assert dict(dims_of(unit)) == dims

    def test_dims_of_dimensionless_empty_counter(self):
        assert dims_of("%") == {}

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("kW", "MW"),
            ("kWh", "MWh"),
            ("tCO2/MWh", "kg/kWh"),
            ("kWh·kgCO2/kWh", "tCO2"),
            ("m³·kgCO2/m³", "tCO2"),
            ("CNY/kWh", "元/kWh"),
            ("度", "kWh"),
            ("C", "K"),
            ("kWp", "kW"),
        ],
    )
    def test_assert_same_dims_ok(self, a, b):
        assert_same_dims(a, b)  # 不抛异常

    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("kW", "kWh"),
            ("kWh", "kW"),
            ("kW", "CNY"),
            ("CNY/kWh", "CNY/kW"),
            ("tCO2/MWh", "tCO2/万m³"),
            ("kW·kgCO2/kWh", "tCO2"),
            ("kWh·kgCO2/m³", "tCO2"),
            ("kg/kWh", "W/m²"),
        ],
    )
    def test_assert_same_dims_mismatch(self, a, b):
        with pytest.raises(UnitError):
            assert_same_dims(a, b)


# ---------------------------------------------------------------------------
# convert(§4.2,超集:支持复合单位)
# ---------------------------------------------------------------------------
class TestConvert:
    @pytest.mark.parametrize(
        ("value", "frm", "to", "expected"),
        [
            (1000, "kW", "MW", 1.0),
            (3.6e6, "J", "kWh", 1.0),
            (1000, "kWh", "MWh", 1.0),  # 1 MWh = 1000 kWh
            (25, "C", "F", 77.0),
            (0.5, "tCO2/万m³", "kg/m³", 0.05),
            (1000, "kgCO2", "tCO2", 1.0),
            (0.5703, "kgCO2/kWh", "tCO2/MWh", 0.5703),
            (1, "tCO2/GJ", "kgCO2/kWh", 3.6),
            (1, "kgCO2/m³", "tCO2/万m³", 10.0),
            (3, "CNY/kWh", "CNY/MWh", 3000.0),
            (2, "kWp", "MW", 0.002),
            (1, "a", "d", 365.0),
            (3600, "s", "h", 1.0),
            (40, "CNY/kW·月", "CNY/kW·d", 40 / 30),  # 月=30d:日费率=月费率/30
        ],
    )
    def test_convert(self, value, frm, to, expected):
        assert convert(value, frm, to) == approx(expected)

    def test_convert_cross_dims_rejected(self):
        with pytest.raises(UnitError):
            convert(1, "kW", "kWh")

    def test_convert_unknown_rejected(self):
        with pytest.raises(UnitError):
            convert(1, "kW", "bogus")


# ---------------------------------------------------------------------------
# Quantity(§4.2)
# ---------------------------------------------------------------------------
class TestQuantity:
    def test_fields(self):
        q = Quantity(value=1000, unit="kW", si_value=to_si(1000, "kW"), si_unit=si_unit_of("kW"))
        assert q == Quantity(value=1000, unit="kW", si_value=1e6, si_unit="W")

    def test_float_returns_si(self):
        assert float(Quantity(1000, "kW", to_si(1000, "kW"), "W")) == approx(1e6)
        assert float(Quantity(25, "C", to_si(25, "C"), "K")) == approx(298.15)

    def test_to(self):
        q = Quantity(1000, "kW", to_si(1000, "kW"), "W")
        assert q.to("MW") == approx(1.0)
        assert q.to("kW") == approx(1000.0)
        assert Quantity(25, "C", to_si(25, "C"), "K").to("K") == approx(298.15)
        assert Quantity(3, "CNY/kWh", to_si(3, "CNY/kWh"), "CNY/J").to("CNY/MWh") == approx(3000.0)

    def test_to_cross_dims_rejected(self):
        q = Quantity(1000, "kW", to_si(1000, "kW"), "W")
        with pytest.raises(UnitError):
            q.to("kWh")
        with pytest.raises(UnitError):
            q.to("J")

    def test_frozen(self):
        q = Quantity(1000, "kW", 1e6, "W")
        with pytest.raises(FrozenInstanceError):
            q.value = 1  # frozen dataclass 拒绝赋值


# ---------------------------------------------------------------------------
# unit_meta(§4.2,前端渲染/校验用)
# ---------------------------------------------------------------------------
class TestUnitMeta:
    def test_single_unit(self):
        meta = unit_meta("kW")
        assert meta["unit"] == "kW"
        assert meta["category"] == "power"
        assert meta["si_unit"] == "W"
        assert meta["to_si"] == approx(1e3)
        assert meta["dims"] == {"power": 1}
        assert meta["precision_digits"] == 1
        assert meta["symbol_zh"] == "千瓦"
        assert meta["symbol_en"] == "kW"

    def test_percent(self):
        meta = unit_meta("%")
        assert meta["category"] == "dimensionless"
        assert meta["to_si"] == approx(0.01)
        assert meta["dims"] == {}

    def test_composite(self):
        meta = unit_meta("CNY/kWh")
        assert meta["category"] == "composite"
        assert meta["si_unit"] == "CNY/J"
        assert meta["to_si"] == approx(1 / 3.6e6)
        assert meta["dims"] == {"currency": 1, "energy": -1}

    def test_alias_input(self):
        assert unit_meta("元/kWh")["unit"] == "CNY/kWh"

    def test_unknown_raises(self):
        with pytest.raises(UnitError):
            unit_meta("bogus")


# ---------------------------------------------------------------------------
# 注册表与既有 core/units.py 兼容
# ---------------------------------------------------------------------------
class TestRegistryCompat:
    def test_extended_units_present(self):
        for uid in ("kg", "t", "tCO2", "m³", "千m³", "V", "kV", "MV", "m²", "-", "%", "d", "月"):
            assert uid in UNITS

    def test_base_units_untouched(self):
        # 01 定案 §4.1:core/units.py 为唯一换算入口(扩展注册表直接并入),
        # 新词条(kWp 等)以别名并入、既有词条系数不变
        assert "kg" in base_units.UNITS  # 扩展注册表并入 core/units.py
        assert "月" in base_units.UNITS
        assert base_units.UNITS["kW"].to_si == 1e3
        assert base_units.UNITS["kW"].symbol_en == "kW"

    def test_alias_map_extended(self):
        assert ALIAS_MAP["kwp"] == "kW"
        assert ALIAS_MAP["mwp"] == "MW"
        assert ALIAS_MAP["°c"] == "C"
        assert ALIAS_MAP["tco2"] == "tCO2"
        assert ALIAS_MAP["月"] == "月"
        # 冲突先注册者优先:度 → kWh(能量)而非 deg(角度)
        assert ALIAS_MAP["度"] == "kWh"

    def test_affine_units(self):
        assert AFFINE_UNITS == frozenset({"C", "F"})

    def test_is_known_unit(self):
        assert is_known_unit("kWh")
        assert is_known_unit("CNY/kWh")
        assert is_known_unit("kWp")
        assert is_known_unit("度")
        assert not is_known_unit("bogus")
        assert not is_known_unit("")

    def test_base_format_value_still_works(self):
        # 与既有 units.py 的展示函数兼容(金额 Decimal 重算语义不变)
        assert "千瓦时" in format_value(3.6, "kWh")
        assert "3.6 kW" in format_value(3.6, "kW", lang="en")

    def test_convert_via_base_alias(self):
        # 既有别名(度)在本扩展 convert 中同样生效
        assert convert(1, "度", "kWh") == approx(1.0)
