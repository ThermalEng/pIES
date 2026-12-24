"""单位模块单元测试:换算正确性、跨类拒绝、仿射温度、中英展示格式。"""

import pytest

from iesplan.core.units import (
    UnitError,
    convert,
    energy_to_joules,
    format_value,
    power_to_watts,
    temperature_kelvin,
)


class TestConvertEnergy:
    """能量换算(02 §2.2:1 kWh = 3.6e6 J)。"""

    @pytest.mark.parametrize(
        "value, from_unit, to_unit, expected",
        [
            (1.0, "kWh", "J", 3.6e6),
            (1.0, "MWh", "J", 3.6e9),
            (1.0, "GJ", "J", 1e9),
            (1.0, "J", "J", 1.0),
            (2.5, "kWh", "MWh", 2.5 / 1000.0),
            (1000.0, "kWh", "MWh", 1.0),
            (1.0, "kcal", "J", 4186.8),
            (3.6e6, "J", "kWh", 1.0),
            # 别名(04 §8.2:"度" = kWh)
            (1.0, "度", "J", 3.6e6),
        ],
    )
    def test_convert(self, value, from_unit, to_unit, expected):
        assert convert(value, from_unit, to_unit) == pytest.approx(expected)

    def test_energy_to_joules(self):
        assert energy_to_joules(1.0, "kWh") == pytest.approx(3.6e6)
        assert energy_to_joules(1.0, "MWh") == pytest.approx(3.6e9)
        assert energy_to_joules(1.0, "GJ") == pytest.approx(1e9)
        assert energy_to_joules(1.0, "J") == 1.0


class TestConvertPower:
    """功率换算(02 §2.2:1 kW = 1e3 W)。"""

    def test_power_to_watts(self):
        assert power_to_watts(1.0, "kW") == pytest.approx(1000.0)
        assert power_to_watts(1.0, "MW") == pytest.approx(1e6)
        assert power_to_watts(1.0, "W") == 1.0
        assert power_to_watts(2.5, "MW") == pytest.approx(2.5e6)

    def test_convert_between_power_units(self):
        assert convert(1000.0, "kW", "MW") == pytest.approx(1.0)
        assert convert(1.0, "MW", "kW") == pytest.approx(1000.0)
        assert convert(1.0, "GW", "MW") == pytest.approx(1000.0)


class TestConvertTemperature:
    """温度仿射换算(02 §2.2:T[K] = θ[°C] + 273.15)。"""

    def test_temperature_kelvin(self):
        assert temperature_kelvin(0.0, "C") == pytest.approx(273.15)
        assert temperature_kelvin(25.0, "C") == pytest.approx(298.15)
        assert temperature_kelvin(273.15, "K") == pytest.approx(273.15)

    def test_kelvin_to_celsius(self):
        assert convert(273.15, "K", "C") == pytest.approx(0.0)
        assert convert(298.15, "K", "C") == pytest.approx(25.0)
        assert convert(0.0, "C", "F") == pytest.approx(32.0)
        assert convert(100.0, "C", "K") == pytest.approx(373.15)


class TestConvertOther:
    """时长/角度/金额换算。"""

    def test_duration(self):
        assert convert(1.0, "h", "s") == 3600.0
        assert convert(1.0, "min", "s") == 60.0
        assert convert(1.0, "a", "h") == pytest.approx(8760.0)

    def test_angle(self):
        assert convert(180.0, "deg", "rad") == pytest.approx(3.141592653589793)
        assert convert(3.141592653589793, "rad", "deg") == pytest.approx(180.0)

    def test_currency_same_unit(self):
        assert convert(1.0, "CNY", "CNY") == 1.0


class TestMultiCurrencyUnits:
    """Slice 3 多币种单位登记与非固定汇率币种折算阻断（NON_CONVERTIBLE_CURRENCIES）。"""

    @pytest.mark.parametrize("code", ("CNY", "USD", "EUR", "JPY", "GBP"))
    def test_currency_registered_and_dims(self, code):
        from iesplan.core.units import dims_of, is_known_unit, normalize_unit

        assert is_known_unit(code)
        assert normalize_unit(code) == code
        assert dict(dims_of(code)) == {"currency": 1}
        assert dict(dims_of(f"{code}/kWh")) == {"currency": 1, "energy": -1}
        assert dict(dims_of(f"{code}/kW")) == {"currency": 1, "power": -1}
        assert dict(dims_of(f"{code}/kWh/a")) == {"currency": 1, "energy": -1, "time": -1}

    @pytest.mark.parametrize("code", ("USD", "EUR", "JPY", "GBP"))
    def test_non_convertible_currencies_blocked(self, code):
        from iesplan.core.units import NON_CONVERTIBLE_CURRENCIES, from_si, to_si

        assert code in NON_CONVERTIBLE_CURRENCIES
        for unit in (code, f"{code}/kWh", f"{code}/kW"):
            with pytest.raises(UnitError):
                to_si(10.0, unit)
            with pytest.raises(UnitError):
                from_si(10.0, unit)
        with pytest.raises(UnitError):
            convert(10.0, code, "CNY")
        with pytest.raises(UnitError):
            convert(10.0, "CNY", code)
        with pytest.raises(UnitError):
            convert(10.0, code, code)

    def test_non_convertible_currencies_derived_from_units(self):
        from iesplan.core.units import (
            CATEGORY_CURRENCY,
            NON_CONVERTIBLE_CURRENCIES,
            SI_BASE_SYMBOL,
            UNITS,
        )

        expected = frozenset(
            sym
            for sym, spec in UNITS.items()
            if spec.category == CATEGORY_CURRENCY and sym != SI_BASE_SYMBOL[CATEGORY_CURRENCY]
        )
        assert NON_CONVERTIBLE_CURRENCIES == expected
        assert SI_BASE_SYMBOL[CATEGORY_CURRENCY] not in NON_CONVERTIBLE_CURRENCIES


class TestConvertErrors:
    """拒绝非法输入。"""

    def test_cross_category_rejected(self):
        with pytest.raises(UnitError):
            convert(1.0, "kWh", "kW")

    def test_unknown_unit_rejected(self):
        with pytest.raises(UnitError):
            convert(1.0, "not_a_unit", "J")

    def test_case_insensitive(self):
        assert convert(1.0, "KWH", "J") == pytest.approx(3.6e6)


class TestUnitsCompatible:
    """iesplan.core.units.units_compatible 严格同量纲且同币种判定。"""

    def test_compatible_and_incompatible_pairs(self):
        from iesplan.core.units import units_compatible

        assert units_compatible("kW", "MW") is True
        assert units_compatible("kWh", "MWh") is True
        assert units_compatible("", "1") is True
        assert units_compatible(None, "-") is True
        assert units_compatible("USD", "USD") is True
        assert units_compatible("USD/kWh", "USD/kWh") is True
        for left, right in (
            ("USD/MWh", "USD/kWh"),
            ("EUR/MW", "EUR/kW"),
            ("万元/kW", "CNY/MW"),
        ):
            assert units_compatible(left, right) is True
            assert units_compatible(right, left) is True

        assert units_compatible("kWh", "kW") is False
        assert units_compatible("USD/MWh", "USD/kW") is False
        assert units_compatible("EUR/MW", "GBP/kW") is False
        assert units_compatible("CNY", "USD") is False
        assert units_compatible("CNY/kWh", "USD/kWh") is False
        assert units_compatible("EUR/kW", "GBP/kW") is False
        assert units_compatible("kW", "unknown_unit") is False
        assert units_compatible("unknown_a", "unknown_b") is False


class TestFormatValue:
    """中英展示格式(仅展示,不用于计算)。"""

    def test_zh(self):
        assert format_value(3.6, "kWh", "zh") == "3.6 千瓦时"
        assert format_value(1.0, "MW", "zh") == "1 兆瓦"

    def test_en(self):
        assert format_value(3.6, "kWh", "en") == "3.6 kWh"
        assert format_value(25.0, "C", "en") == "25 °C"

    def test_format_from_decimal_str(self):
        # 金额类(展示层用 Decimal)
        assert format_value("12.34", "CNY", "zh") == "12.34 元"
