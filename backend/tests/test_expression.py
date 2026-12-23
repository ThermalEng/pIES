"""表达式引擎单元测试:正确求值、白名单安全、恶意输入拒绝。"""

import pytest

from iesplan.core.expression import (
    ExpressionCodeError,
    ExpressionDimensionError,
    ExpressionError,
    ExpressionSecurityError,
    ExpressionSyntaxError,
    ExpressionTypeError,
    _dim_of,
    parse_expr,
    rewrite_unit_suffixes,
)

VARS = {"a", "b", "x", "y", "theta"}


class TestCompile:
    """表达式编译、函数白名单与量纲推导。"""

    def test_arithmetic_and_functions(self):
        for text in (
            "a * 2 + b / 3",
            "-a + b",
            "a ^ 2",
            "2 ** 10",
            "abs(a)",
            "min(a, b, x)",
            "max(a, b)",
            "sin(90)",
            "cos(0)",
            "tan(45)",
            "sqrt(16)",
            "exp(0)",
            "log(2.718281828459045)",
            "pow(2, 8)",
            "a > b",
            "a >= 2 and b < 5",
            "a >= 2 or b < 5",
            "a != b",
            "if(x > 10, x * 0.5, x)",
            "(a + b) * (a - b)",
        ):
            compiled = parse_expr(text, VARS)
            assert isinstance(compiled.ir, tuple)

    def test_compiled_metadata(self):
        expr = parse_expr("a + b * 2", VARS)
        assert expr.text == "a + b * 2"
        assert expr.allowed_vars == frozenset(VARS)
        assert isinstance(expr.ir, tuple)


class TestDimChecks:
    """量纲一致性(04 §4.2 步骤 3)。"""

    def test_add_mismatch_rejected(self):
        dims = {"a": _dim_of({"power": 1}), "b": _dim_of({"energy": 1})}
        with pytest.raises(ExpressionDimensionError) as ei:
            parse_expr("a + b", VARS, var_dims=dims)
        assert ei.value.code == "EXPR-DIM-001"

    def test_mul_combines_dims(self):
        dims = {"a": _dim_of({"power": 1}), "b": _dim_of({"time": 1})}
        # power * time = energy,与 energy 相加合法
        expr = parse_expr("a * b", VARS, var_dims=dims)
        assert expr.dimension == _dim_of({"energy": 1})

    @pytest.mark.parametrize("source", [
        "a * b == 1 kWh",
        "a * b + 1 kWh == 2 kWh",
        "1 kWh / b == a",
        "1 kWh / a == b",
        "min(a * b, 1 kWh) == 1 kWh",
        "if(a > 0 W, a * b, 1 kWh) == 1 kWh",
        "a * b / 1 kWh == 1",
        "(a * b) ** 2 == (1 kWh) ** 2",
        "1 / (a * b) == 1 / 1 kWh",
    ])
    def test_energy_power_time_equivalence(self, source):
        dims = {"a": _dim_of({"power": 1}), "b": _dim_of({"time": 1})}
        original = {name: value.copy() for name, value in dims.items()}
        parse_expr(source, {"a", "b"}, dims)
        assert dims == original

    @pytest.mark.parametrize("source", [
        "a * b <= 1 kW", "a / b <= 1 kWh", "a * b <= 1 CNY",
    ])
    def test_energy_equivalence_keeps_incompatible_dimensions_rejected(self, source):
        dims = {"a": _dim_of({"power": 1}), "b": _dim_of({"time": 1})}
        with pytest.raises(ExpressionDimensionError):
            parse_expr(source, {"a", "b"}, dims)

    def test_sqrt_even_dims(self):
        dims = {"a": _dim_of({"energy": 2})}
        parse_expr("sqrt(a)", VARS, var_dims=dims)  # 不抛异常
        dims_bad = {"a": _dim_of({"energy": 1})}
        with pytest.raises(ExpressionDimensionError):
            parse_expr("sqrt(a)", VARS, var_dims=dims_bad)

    def test_sin_requires_dimensionless(self):
        dims = {"theta": _dim_of({"angle": 1})}
        with pytest.raises(ExpressionDimensionError):
            parse_expr("sin(theta)", VARS, var_dims=dims)

    def test_compare_mismatch_rejected(self):
        dims = {"a": _dim_of({"power": 1}), "b": _dim_of({"energy": 1})}
        with pytest.raises(ExpressionDimensionError):
            parse_expr("a > b", VARS, var_dims=dims)


class TestSecurity:
    """恶意输入必须被拒绝(04 §4.3 禁止列表)。"""

    def test_unknown_function_rejected(self):
        for text in ["evil(1)", "os.system('ls')", "getattr(a, '__class__')"]:
            with pytest.raises(ExpressionSecurityError):
                parse_expr(text, VARS)

    def test_attribute_access_rejected(self):
        with pytest.raises(ExpressionSecurityError):
            parse_expr("a.__class__", VARS)

    def test_import_call_rejected(self):
        with pytest.raises(ExpressionSecurityError):
            parse_expr("__import__('os')", VARS)

    def test_variables_with_common_substrings_are_allowed(self):
        values = {"grid_import": 4, "valve_open": 1, "eval_cost": 2}
        expr = parse_expr("grid_import + valve_open + eval_cost", values)
        assert expr.allowed_vars == frozenset(values)

    def test_eval_exec_rejected(self):
        with pytest.raises(ExpressionSecurityError):
            parse_expr("eval('1+1')", VARS)
        with pytest.raises(ExpressionSecurityError):
            parse_expr("exec('x=1')", VARS)

    def test_string_literal_rejected(self):
        with pytest.raises(ExpressionSecurityError):
            parse_expr("'hello'", VARS)
        with pytest.raises(ExpressionSecurityError):
            parse_expr("a + 'x'", VARS)

    def test_lambda_and_comprehension_rejected(self):
        with pytest.raises(ExpressionSecurityError):
            parse_expr("lambda x: x", VARS)
        with pytest.raises(ExpressionSecurityError):
            parse_expr("[a for a in [1,2]]", VARS)

    def test_list_dict_literals_rejected(self):
        with pytest.raises(ExpressionSecurityError):
            parse_expr("[1, 2, 3]", VARS)
        with pytest.raises(ExpressionSecurityError):
            parse_expr("{'k': 1}", VARS)

    def test_subscript_rejected(self):
        with pytest.raises(ExpressionSecurityError):
            parse_expr("a[0]", VARS)

    def test_unknown_variable_rejected(self):
        with pytest.raises(ExpressionCodeError) as ei:
            parse_expr("zzz + 1", VARS)
        assert ei.value.code == "EXPR-CODE-001"

    def test_syntax_error(self):
        with pytest.raises(ExpressionSyntaxError):
            parse_expr("a +", VARS)
        with pytest.raises(ExpressionSyntaxError):
            parse_expr("", VARS)

    def test_pow_non_constant_exponent(self):
        with pytest.raises(ExpressionTypeError):
            parse_expr("a ^ b", VARS)

    def test_no_runtime_code_execution(self):
        """恶意输入在 parse 阶段即被拦截。"""
        for text in ["__builtins__", "().__class__", "open('/etc/passwd')"]:
            with pytest.raises(ExpressionError):
                parse_expr(text, VARS)


class TestUnitSuffixRewriting:
    """显式单位后缀改写与量纲校验。"""

    def test_unit_suffix_constant_si_value(self):
        """显式单位后缀常量换算为 SI 数值(codex 二次审核 High-4)。"""
        dims: dict = {}
        _, _, values = rewrite_unit_suffixes("pv >= 50 kW", dims)
        qconst = next(iter(values))
        assert values[qconst] == pytest.approx(50000.0)

        pv_dims = {"pv": _dim_of({"power": 1})}
        parse_expr("pv >= 50 kW", {"pv"}, dict(pv_dims))
        parse_expr("pv >= 50000 W", {"pv"}, dict(pv_dims))

        t_dims = {"t": _dim_of({"temperature": 1})}
        parse_expr("t >= 25 C", {"t"}, dict(t_dims))
        parse_expr("t >= 298.15 K", {"t"}, dict(t_dims))

    def test_unit_suffix_scientific_and_chinese_numeral(self):
        """科学计数/中文数字后缀换算(codex 二次审核 Low-2)。"""
        dims: dict = {}
        _, _, values = rewrite_unit_suffixes("p >= 1.5e3 kW", dims)
        assert next(iter(values.values())) == pytest.approx(1.5e6)

        dims2: dict = {}
        _, _, values2 = rewrite_unit_suffixes("p >= 1.5万 kW", dims2)
        assert next(iter(values2.values())) == pytest.approx(1.5e7)

        dims3: dict = {}
        _, _, values3 = rewrite_unit_suffixes("r >= 10 %", dims3)
        assert next(iter(values3.values())) == pytest.approx(0.1)

    def test_unit_suffix_compound_units(self):
        """复合单位后缀常量(含上标 m³/h、m3/h、kg/h、t/h)复用单位解析并保持除法不误吞。"""
        flow_dims = {"p1": _dim_of({"volume": 1, "time": -1})}
        for expr in ("p1 <= 360 m³/h", "p1 <= 360 m3/h"):
            dims: dict = dict(flow_dims)
            rewritten, out_dims, values = rewrite_unit_suffixes(expr, dims)
            assert len(values) == 1
            qconst = next(iter(values))
            assert values[qconst] == pytest.approx(0.1)
            assert out_dims[qconst] == _dim_of({"volume": 1, "time": -1})
            parse_expr(expr, {"p1"}, dict(flow_dims))

        mass_dims = {"m1": _dim_of({"mass": 1, "time": -1})}
        parse_expr("m1 <= 3.6 t/h", {"m1"}, dict(mass_dims))
        parse_expr("m1 <= 10 kg/s", {"m1"}, dict(mass_dims))

        # 带空格除法不误吞分母数字
        div_dims: dict = {}
        rewritten_div, _, div_values = rewrite_unit_suffixes("p >= 10 kW / 2", div_dims)
        assert rewritten_div.endswith("/ 2")
        assert next(iter(div_values.values())) == pytest.approx(10000.0)
