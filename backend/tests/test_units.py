"""单位模块单元测试:换算正确性、跨类拒绝、仿射温度、中英展示格式。"""

import pytest

from iesplan.core.econ_units import (
    check_unit_currency_and_dims,
    extract_currency,
    parse_money_atom,
)
from iesplan.core.units import (
    UnitError,
    convert,
    dims_of,
    format_value,
)


class TestEconomicsCompositeUnits:
    @pytest.mark.parametrize(
        "unit, property_unit, currency, expected_dims, require_slash",
        [
            ("CNY·m2/W", "W/m2", "CNY", {"currency": 1}, False),
            ("USD*m2/W", "W/m2", "USD", {"currency": 1}, False),
            ("EUR·m3/kWh", "kWh/m3", "EUR", {"currency": 1}, False),
            ("JPY·h/m3", "m3/h", "JPY", {"currency": 1}, False),
            ("GBP·K", "1/K", "GBP", {"currency": 1}, False),
            ("CNY·m2/W/a", "W/m2", "CNY", {"currency": 1, "time": -1}, True),
        ],
    )
    def test_property_reciprocal_cost_crosses_money_boundary(
        self, unit, property_unit, currency, expected_dims, require_slash
    ):
        atom = parse_money_atom({"value": "10", "unit": unit})
        assert not isinstance(atom, str), atom
        assert extract_currency(atom[1]) == currency
        assert check_unit_currency_and_dims(
            atom[1],
            currency=currency,
            extra_dims=dict(dims_of(property_unit)),
            expected_dims=expected_dims,
            require_slash=require_slash,
        ) == (currency, None)

    @pytest.mark.parametrize("unit", ["kW/CNY", "m2·CNY/W"])
    def test_currency_must_be_first_factor(self, unit):
        assert extract_currency(unit) is None
        assert check_unit_currency_and_dims(unit, currency="CNY") == (None, "missing_currency")

    @pytest.mark.parametrize("unit", ["CNY", "CNY·K"])
    def test_rate_still_requires_explicit_denominator(self, unit):
        assert check_unit_currency_and_dims(unit, currency="CNY", require_slash=True) == (
            "CNY",
            "missing_denominator",
        )

    def test_composite_cost_still_requires_matching_currency(self):
        assert check_unit_currency_and_dims(
            "USD·m2/W", currency="CNY", extra_dims=dict(dims_of("W/m2"))
        ) == ("USD", "currency_mismatch:CNY!=USD")

    def test_composite_cost_still_requires_matching_dimensions(self):
        currency, error = check_unit_currency_and_dims(
            "CNY·m2/W", currency="CNY", extra_dims=dict(dims_of("kW"))
        )
        assert currency == "CNY"
        assert error is not None and error.startswith("dimension_mismatch:")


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
            # GB/T 2589—2020 标准煤当量（严格归属能量量纲）
            (1.0, "kgce", "J", 29_307_600.0),
            (1.0, "tce", "J", 29_307_600_000.0),
            (1.0, "tce", "kgce", 1000.0),
            (1.0, "kgce", "MJ", 29.3076),
            (1.0, "tce", "GJ", 29.3076),
            # 别名(04 §8.2:"度" = kWh)
            (1.0, "度", "J", 3.6e6),
            (1.0, "千克标准煤", "kgce", 1.0),
            (1.0, "吨标准煤", "tce", 1.0),
        ],
    )
    def test_convert(self, value, from_unit, to_unit, expected):
        assert convert(value, from_unit, to_unit) == pytest.approx(expected)

    def test_coal_equivalent_strictly_energy_dimension_and_algebra(self):
        from iesplan.core.units import CATEGORY_ENERGY, UNITS, units_compatible

        assert UNITS["kgce"].category == CATEGORY_ENERGY
        assert UNITS["tce"].category == CATEGORY_ENERGY
        assert dims_of("kgce") == {"energy": 1}
        assert dims_of("tce") == {"energy": 1}

        # Must never mix with mass / CO2 mass units
        for mass_unit in ("kg", "t", "kgCO2", "tCO2"):
            assert not units_compatible("kgce", mass_unit)
            assert not units_compatible("tce", mass_unit)
            with pytest.raises(UnitError):
                convert(1.0, "tce", mass_unit)

        # Dimensional algebra: kWh*(kgce/kWh)->tce, m³*(kgce/m³)->tce, (tCO2/tce)*tce->tCO2
        assert dims_of("kgce/kWh") == {}
        assert dims_of("m³") == {"volume": 1}
        assert dims_of("kgce/m³") == {"energy": 1, "volume": -1}
        assert dims_of("tCO2/tce") == {"mass": 1, "energy": -1}
        assert convert(1000.0 * 0.1229, "kgce", "tce") == pytest.approx(0.1229)
        assert units_compatible("kgce/kWh", "1")
        assert units_compatible("tCO2/tce", "kgCO2/kWh")

    def test_energy_to_joules(self):
        assert convert(1.0, "kWh", "J") == pytest.approx(3.6e6)
        assert convert(1.0, "MWh", "J") == pytest.approx(3.6e9)
        assert convert(1.0, "GJ", "J") == pytest.approx(1e9)
        assert convert(1.0, "J", "J") == 1.0


class TestConvertPower:
    """功率换算(02 §2.2:1 kW = 1e3 W)。"""

    def test_power_to_watts(self):
        assert convert(1.0, "kW", "W") == pytest.approx(1000.0)
        assert convert(1.0, "MW", "W") == pytest.approx(1e6)
        assert convert(1.0, "W", "W") == 1.0
        assert convert(2.5, "MW", "W") == pytest.approx(2.5e6)

    def test_convert_between_power_units(self):
        assert convert(1000.0, "kW", "MW") == pytest.approx(1.0)
        assert convert(1.0, "MW", "kW") == pytest.approx(1000.0)
        assert convert(1.0, "GW", "MW") == pytest.approx(1000.0)


class TestConvertTemperature:
    """温度仿射换算(02 §2.2:T[K] = θ[°C] + 273.15)。"""

    def test_temperature_kelvin(self):
        assert convert(0.0, "C", "K") == pytest.approx(273.15)
        assert convert(25.0, "C", "K") == pytest.approx(298.15)
        assert convert(273.15, "K", "K") == pytest.approx(273.15)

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


class TestFrontendUnitVocabularyParity:
    """前后端单位与币种词表一致性守卫(防止 contracts/public_format.py 与前端镜像漂移)。"""

    @staticmethod
    def _repo_root():
        import os
        from pathlib import Path

        env_root = os.environ.get("PIES_REPO_ROOT")
        if env_root:
            return Path(env_root)
        return Path(__file__).resolve().parents[2]

    @staticmethod
    def _parse_frontend_currency_module(text: str) -> tuple[list[str], dict[str, str]]:
        import re

        cur_match = re.search(
            r"export const SUPPORTED_CURRENCIES\s*=\s*\[([^\]]+)\]\s*as const",
            text,
        )
        assert cur_match is not None, "SUPPORTED_CURRENCIES not found in frontend/src/shared/units.ts"
        currencies = re.findall(r"'([^']+)'", cur_match.group(1))

        map_match = re.search(
            r"export const CURRENCY_ALIAS_MAP[^=]*=\s*\{([^}]+)\}",
            text,
            re.DOTALL,
        )
        assert map_match is not None, "CURRENCY_ALIAS_MAP not found in frontend/src/shared/units.ts"
        alias_map: dict[str, str] = {}
        for line in map_match.group(1).splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("//"):
                continue
            entry = re.match(r"^(?:'([^']+)'|\"([^\"]+)\"|([^\s:]+))\s*:\s*'([^']+)'", stripped)
            assert entry is not None, f"Unable to parse CURRENCY_ALIAS_MAP line: {line!r}"
            key = entry.group(1) or entry.group(2) or entry.group(3)
            alias_map[key] = entry.group(4)
        return currencies, alias_map

    @staticmethod
    def _parse_generator_dag_units(
        text: str,
        currencies: list[str],
        currency_alias_map: dict[str, str],
    ) -> tuple[list[tuple[str, str | None, list[str]]], list[str], set[str]]:
        import re

        vocab_match = re.search(
            r"const PUBLIC_UNIT_VOCABULARY[^=]*=\s*\[(.*?)\n\]",
            text,
            re.DOTALL,
        )
        assert vocab_match is not None, "PUBLIC_UNIT_VOCABULARY not found in generatorDag.ts"

        entries: list[tuple[str, str | None, list[str]]] = []
        body = vocab_match.group(1)
        idx = 0
        lines = body.splitlines()
        while idx < len(lines):
            stripped = lines[idx].strip()
            if not stripped or stripped.startswith("//"):
                idx += 1
                continue
            if stripped.startswith("...SUPPORTED_CURRENCIES.map("):
                for code in currencies:
                    aliases = [
                        alias
                        for alias, target in currency_alias_map.items()
                        if target == code and alias != code
                    ]
                    entries.append((code, f"currency:{code}", aliases))
                while idx < len(lines) and not lines[idx].strip().endswith("]),"):
                    idx += 1
                idx += 1
                continue
            row = re.match(
                r"^\['([^']+)',\s*(null|'[^']+'),\s*\[([^\]]*)\]\],?$",
                stripped,
            )
            assert row is not None, f"Unable to parse PUBLIC_UNIT_VOCABULARY line: {lines[idx]!r}"
            uid = row.group(1)
            raw_dim = row.group(2)
            dim = None if raw_dim == "null" else raw_dim.strip("'")
            aliases = re.findall(r"'([^']+)'", row.group(3))
            entries.append((uid, dim, aliases))
            idx += 1

        mult_match = re.search(
            r"const UNIT_MULTIPLIER_PREFIXES[^=]*=\s*\[([^\]]+)\]",
            text,
        )
        assert mult_match is not None, "UNIT_MULTIPLIER_PREFIXES not found in generatorDag.ts"
        multipliers = re.findall(r"'([^']+)'", mult_match.group(1))

        affine_match = re.search(
            r"const AFFINE_UNIT_IDS\s*=\s*new Set<string>\(\[([^\]]+)\]\)",
            text,
        )
        assert affine_match is not None, "AFFINE_UNIT_IDS not found in generatorDag.ts"
        affine_ids = set(re.findall(r"'([^']+)'", affine_match.group(1)))

        return entries, multipliers, affine_ids

    def test_frontend_mirrors_match_contracts_public_format(self):
        from contracts import public_format
        from iesplan.core import econ_units, units

        assert econ_units.units_compatible is units.units_compatible

        root = self._repo_root()
        shared_units_ts = (root / "frontend/src/shared/units.ts").read_text(encoding="utf-8")
        unit_dimensions_ts = (
            root / "frontend/src/shared/unitDimensions.ts"
        ).read_text(encoding="utf-8")

        fe_currencies, fe_currency_aliases = self._parse_frontend_currency_module(shared_units_ts)
        expected_currencies = [
            uid for uid, cat, _ in public_format.PUBLIC_UNIT_VOCABULARY if cat == "currency"
        ]
        assert fe_currencies == expected_currencies
        assert set(fe_currencies) == set(public_format.PUBLIC_CURRENCIES)
        assert {k.lower(): v for k, v in fe_currency_aliases.items()} == dict(
            public_format.PUBLIC_CURRENCY_ALIASES
        )

        fe_vocab, fe_multipliers, fe_affine = self._parse_generator_dag_units(
            unit_dimensions_ts,
            fe_currencies,
            fe_currency_aliases,
        )
        expected_order_and_dims = [
            (
                uid,
                f"currency:{uid}"
                if category == "currency"
                else public_format.PUBLIC_UNIT_DIM_BY_CATEGORY[category],
            )
            for uid, category, _ in public_format.PUBLIC_UNIT_VOCABULARY
        ]
        assert [(uid, dim) for uid, dim, _ in fe_vocab] == expected_order_and_dims

        fe_alias_table: dict[str, str] = {}
        for uid, _, aliases in fe_vocab:
            for tok in (uid, *aliases):
                key = tok.lower()
                if key not in fe_alias_table:
                    fe_alias_table[key] = uid
        assert fe_alias_table == dict(public_format.PUBLIC_UNIT_ALIAS_MAP)
        assert fe_multipliers == list(public_format.PUBLIC_UNIT_MULTIPLIERS)
        assert fe_affine == set(public_format.PUBLIC_AFFINE_UNITS)
