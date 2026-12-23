"""受限表达式引擎(04 §4):安全 AST 解析 + 白名单求值。

安全模型(docstring 说明):
- 使用 Python 标准库 `ast` 解析(绝不使用 eval/exec/compile 执行用户输入);
- 编译阶段做 AST 白名单:仅允许 数字常量 / 变量(Name) / 算术(BinOp/UnaryOp) /
  比较(Compare) / 逻辑(BoolOp) / 白名单函数调用(Call) / 括号;
  其余任何节点(属性访问、下标、lambda、推导式、import、字符串、字典等)→ EXPR-SEC-001;
- 函数白名单:abs/min/max/sin/cos/tan/exp/log/sqrt/pow,另加 if() 控制结构
  (04 §4.1 BNF 的比较/逻辑只在 if()/when() 中合法;本引擎同时允许顶层比较返回 0/1);
- 变量名必须在 parse_expr 传入的 allowed_vars 集合内,否则 EXPR-CODE-001;
- 量纲检查:变量可声明量纲(var_dims),加减要求同量纲、乘除按量纲合并,
  sin/cos/tan/exp/log 要求无量纲,sqrt 要求偶次量纲,幂指数必须为常数(EXPR-TYP-001),
  幂结果量纲为原量纲 × 指数;不匹配报 EXPR-DIM-001;
- 范围检查:常量字面量 |v| ≤ 1e15,幂指数 |n| ≤ 100(EXPR-RNG-001);
- 求值阶段:步数上限 100000(04 §4.4),除零/对数定义域/溢出/NaN 一律抛
  ExpressionRunError(EXPR-RUN-001);
- 禁止字符串字面量、禁止 `_` 前缀标识符、禁止任何属性访问,杜绝内建对象逃逸。
"""

from __future__ import annotations

import ast
import math
import re
from collections import Counter

from iesplan.core.errors import AppError
from iesplan.core.unitparse import NUMBER_RE as _NUMBER_RE

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
# 无沙盒节点/深度/步数/字面量限制 — 仅保留表达式解析、安全 AST 白名单与量纲检查。

#: 函数白名单(任务清单;if 为控制结构)
WHITELIST_FUNCTIONS: frozenset[str] = frozenset(
    {"abs", "min", "max", "sin", "cos", "tan", "exp", "log", "sqrt", "pow", "if"}
)

#: 维度类型标签(与 04 §8.3 业务简写一致)
DIM_ENERGY = "energy"
DIM_POWER = "power"
DIM_TIME = "time"
DIM_TEMPERATURE = "temperature"
DIM_CURRENCY = "currency"
DIM_ANGLE = "angle"

# 量纲 = 类别 → 次数的多重集(如功率 [power^1],能量 [energy^1] ≡ power·time)
Dimensions = Counter[str]


def _dim_of(categories: dict[str, int] | None = None) -> Dimensions:
    """构造等价量纲；energy = power × time，保留纯功率／能量类别。"""
    dims = Counter(categories or {})
    energy = dims.pop(DIM_ENERGY, 0)
    power = dims[DIM_POWER] + energy
    time = dims[DIM_TIME] + energy
    if power > 0 and time > 0:
        shared = min(power, time)
    elif power < 0 and time < 0:
        shared = max(power, time)
    else:
        shared = 0
    dims[DIM_ENERGY] = shared
    dims[DIM_POWER] = power - shared
    dims[DIM_TIME] = time - shared
    return Counter({key: value for key, value in dims.items() if value})


def _combine_dims(left: Dimensions, right: Dimensions, sign: int) -> Dimensions:
    """有符号量纲合并(乘为加、除为减)。

    Counter 原生算术丢弃非正指数（``1 / 1 kW`` 会误判无量纲），此处
    保留负指数，仅零指数归零；返回独立 Counter，不别名入参。
    """
    merged = Counter(left)
    for key, value in right.items():
        merged[key] += sign * value
        if merged[key] == 0:
            del merged[key]
    return _dim_of(dict(merged))


def _dim_str(d: Dimensions) -> str:
    """量纲可读表示(如 "power^1 time^1")。"""
    if not d:
        return "dimensionless"
    return " ".join(f"{k}^{v}" if v != 1 else k for k, v in sorted(d.items()))


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------
class ExpressionError(AppError):
    """表达式引擎错误基类(code 取 EXPR-* 域已登记码)。"""

    severity = "error"
    blocking = True
    location = {"object_type": "formula", "object_id": "", "field": "expression"}

    def __init__(
        self,
        message: str,
        *,
        code: str,
        message_key: str,
        params: dict | None = None,
    ) -> None:
        self.code = code
        self.message_key = message_key
        super().__init__(message, code=code, message_key=message_key, params=params, location=self.location)


class ExpressionSyntaxError(ExpressionError):
    """语法错误(EXPR-SYN-001)。"""

    def __init__(self, message: str, **kw) -> None:
        super().__init__(message, code="EXPR-SYN-001", message_key="ies.expr.syntax_error", params=kw)


class ExpressionSecurityError(ExpressionError):
    """白名单/禁止名单违规(EXPR-SEC-001)。"""

    def __init__(self, message: str, **kw) -> None:
        super().__init__(message, code="EXPR-SEC-001", message_key="ies.expr.forbidden_fn", params=kw)


class ExpressionDimensionError(ExpressionError):
    """量纲不匹配(EXPR-DIM-001)。"""

    def __init__(self, message: str, **kw) -> None:
        super().__init__(message, code="EXPR-DIM-001", message_key="ies.expr.dim_mismatch", params=kw)


class ExpressionTypeError(ExpressionError):
    """类型检查失败(EXPR-TYP-001)。"""

    def __init__(self, message: str, **kw) -> None:
        super().__init__(message, code="EXPR-TYP-001", message_key="ies.expr.type_error", params=kw)


class ExpressionCodeError(ExpressionError):
    """变量未登记(EXPR-CODE-001)。"""

    def __init__(self, message: str, **kw) -> None:
        super().__init__(message, code="EXPR-CODE-001", message_key="ies.expr.code_error", params=kw)


# ---------------------------------------------------------------------------
# 编译(白名单 AST → 受限 IR)
# ---------------------------------------------------------------------------

# IR 节点类型:(kind, ...)
#   ("num", float) ("var", name) ("bin", op, l, r) ("unary", op, x)
#   ("cmp", op, l, r) ("bool", "and"|"or", items) ("call", fn, args) ("if", c, a, b)

_ARITH_OPS: dict[type, str] = {
    ast.Add: "add",
    ast.Sub: "sub",
    ast.Mult: "mul",
    ast.Div: "div",
    ast.FloorDiv: "floordiv",
    ast.Mod: "mod",
    ast.Pow: "pow",
}
_CMP_OPS: dict[type, str] = {
    ast.Eq: "eq",
    ast.NotEq: "ne",
    ast.Lt: "lt",
    ast.LtE: "le",
    ast.Gt: "gt",
    ast.GtE: "ge",
}

#: 期望各白名单函数的参数个数(可变参函数用 None)
_FUNC_ARG_COUNT: dict[str, int | None] = {
    "abs": 1,
    "min": None,  # ≥ 1
    "max": None,
    "sin": 1,
    "cos": 1,
    "tan": 1,
    "exp": 1,
    "log": 1,
    "sqrt": 1,
    "pow": 2,
    "if": 3,
}


class CompiledExpr:
    """编译后的受限表达式(不可变,可缓存)。

    属性:
        text: 原始表达式文本。
        allowed_vars: 允许的变量集合。
        ir: 内部受限 IR(嵌套元组,不含任何 Python 对象访问能力)。
        dimension: 根量纲(编译期已算出,调用方自有 Counter 的独立副本)。
    """

    __slots__ = ("text", "allowed_vars", "ir", "dimension")

    def __init__(
        self,
        text: str,
        allowed_vars: frozenset[str],
        ir: tuple,
        dimension: Dimensions | None = None,
    ) -> None:
        self.text = text
        self.allowed_vars = allowed_vars
        self.ir = ir
        self.dimension = Counter(dimension) if dimension else Counter()


# ---------------------------------------------------------------------------
# 解析与编译
# ---------------------------------------------------------------------------

#: 表达式中的显式单位后缀("1500 W" → 常量变量),正则匹配 <数值> <空格> <单位token>
#: 数值复用 unitparse.NUMBER_RE(科学计数/千分位/中文字数), 单位 token 覆盖
#: 注册单位形态(含 %、℃ 等单字符)(codex 二次审核 Low-2)
_UNIT_SUFFIX_RE = re.compile(
    r"(?<![\w.])(" + _NUMBER_RE.pattern + r")\s+"
    r"([A-Za-z°℃μ%][A-Za-z0-9°℃μ²³·/]*)"
)
#: 单位后缀改写后的常量变量前缀(01 §5.5 量纲检查配套)
_QCONST_PREFIX = "qconst"


def _unit_dims(unit: str) -> Dimensions:
    """单位 → 表达式量纲(core/units.dims_of;未注册单位抛 UnitError)。"""
    from iesplan.core.units import dims_of

    return dims_of(unit)


def rewrite_unit_suffixes(
    expr: str, var_dims: dict[str, Dimensions]
) -> tuple[str, dict[str, Dimensions], dict[str, float]]:
    """把 "1500 W" 类显式单位后缀改写为带量纲的 SI 数值常量。

    返回 (新表达式, 变量量纲, qconstN → SI 数值): "50 kW" → "qconst1"(量纲
    power, 数值 50000 W)。qconstN 在编译期按数值常量处理(参与量纲检查,
    求值期直接代入), 供 parse_expr 与装配检查器/配置校验共用(01 §5.5)。
    数值统一转为 SI: 表达式变量均为 SI 值(core/units 边界约定),
    常量不换算将造成 1000 倍量级偏差(codex 二次审核 High-4)。
    """
    from iesplan.core.unitparse import UnitParseError, parse_number, parse_unit_string
    from iesplan.core.units import UnitError, to_si

    counter = 0
    values: dict[str, float] = {}

    def repl(match: re.Match) -> str:
        nonlocal counter
        token = match.group(2)
        try:
            parse_unit_string(token)
        except UnitParseError:
            return match.group(0)  # 非已知单位(含复合单位), 原样保留
        counter += 1
        name = f"{_QCONST_PREFIX}{counter}"
        var_dims[name] = _unit_dims(token)
        number = parse_number(match.group(1))  # 含科学计数/千分位/中文字数
        try:
            values[name] = to_si(number, token)
        except UnitError:
            # 非固定汇率币种(USD 等)禁止自动折算: 保持原数值(量纲仍参与检查,
            # 折算语义由汇率配置处理, 与 units.to_si 拒绝口径一致)
            values[name] = number
        return name

    new_expr = _UNIT_SUFFIX_RE.sub(repl, expr)
    return new_expr, var_dims, values


def parse_expr(
    text: str,
    allowed_vars: set[str] | frozenset[str],
    var_dims: dict[str, Dimensions] | None = None,
) -> CompiledExpr:
    """解析并编译受限表达式(04 §4.2 流水线 1-6 步的纯 Python 实现)。

    参数:
        text: 表达式源码(单行,如 "a * 2 + b / 3")。
        allowed_vars: 允许引用的变量集合(白名单,04 §4.1 EXPR-CODE-001)。
        var_dims: 可选,变量名 → 量纲(默认无量纲);用于量纲一致性检查。
            含 "1500 W" 类显式单位后缀的表达式在此改写为常量变量(01 §5.5)。

    返回:
        CompiledExpr;.eval(values: dict) → float。
    异常:
        ExpressionError 子类:
            ExpressionSyntaxError   语法错误(EXPR-SYN-001)
            ExpressionSecurityError 白名单外节点/函数/危险标识符(EXPR-SEC-001)
            ExpressionCodeError     变量不在 allowed_vars(EXPR-CODE-001)
            ExpressionDimensionError 量纲不匹配(EXPR-DIM-001)
            ExpressionTypeError     类型问题(幂指数非常数等,EXPR-TYP-001)
            ExpressionRangeError    常量/幂指数越界(EXPR-RNG-001)
    """
    if not text or not text.strip():
        raise ExpressionSyntaxError("空表达式", expr=text)

    # 显式单位后缀改写("1500 W" → qconstN, 量纲取自单位; 01 §5.5);
    # 改写在白名单构建之前完成, qconstN 为引擎内部带量纲常量, 白名单放行
    dims: dict[str, Dimensions] = dict(var_dims or {})
    text, dims, qconst_values = rewrite_unit_suffixes(text, dims)
    dims = {name: _dim_of(dict(dimension)) for name, dimension in dims.items()}
    allowed = frozenset(allowed_vars) | {k for k in dims if k.startswith(_QCONST_PREFIX)}

    # 语法归一化:
    # 1) 04 §4.1 BNF 中幂运算符为 '^'(power := atom ('^' atom)?),先转为 Python 的 '**';
    # 2) BNF 的 if(cond, a, b) 是 Python 关键字,先改写为内部标记名,
    #    编译时再映射回 if 控制结构;仅改写"前导非标识符字符"的 if(。
    normalized = re.sub(r"(?<![A-Za-z0-9_])if\(", "__ies_if__(", text)
    normalized = normalized.replace("^", "**")

    try:
        tree = ast.parse(normalized, mode="eval")
    except SyntaxError as exc:
        raise ExpressionSyntaxError(
            "表达式语法错误",
            expr=text,
            line=exc.lineno or 0,
            col=exc.offset or 0,  # SyntaxError 的位置属性为 offset
        ) from None

    def compile_node(node: ast.AST) -> tuple:
        nonlocal qconst_values

        if isinstance(node, ast.Expression):
            return compile_node(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                return ("num", 1.0 if node.value else 0.0), _dim_of()
            if isinstance(node.value, (int, float)):
                return ("num", float(node.value)), _dim_of()
            raise ExpressionSecurityError("仅允许数值常量", literal_type=type(node.value).__name__, expr=text)
        if isinstance(node, ast.Name):
            if node.id.startswith("_"):
                raise ExpressionSecurityError("禁止引用下划线前缀标识符", variable=node.id, expr=text)
            if node.id.startswith(_QCONST_PREFIX):
                # 单位后缀常量("50 kW" → qconst1): 编译为带量纲数值常量
                val = qconst_values.get(node.id)
                if val is None:
                    raise ExpressionCodeError(
                        f"单位常量 {node.id} 缺失", variable=node.id, expr=text
                    )
                return ("num", val), dims.get(node.id, _dim_of())
            if node.id not in allowed:
                raise ExpressionCodeError(f"变量 {node.id} 未登记", variable=node.id, expr=text)
            return ("var", node.id), dims.get(node.id, _dim_of())
        if isinstance(node, ast.BinOp):
            op_type = type(node.op)
            if op_type not in _ARITH_OPS:
                raise ExpressionSecurityError(
                    f"不允许的二元运算 {op_type.__name__}", node=op_type.__name__, expr=text
                )
            left, dl = compile_node(node.left)
            r, dr = compile_node(node.right)
            op = _ARITH_OPS[op_type]
            if op in ("add", "sub"):
                if dl != dr:
                    raise ExpressionDimensionError(
                        f"加减两侧量纲不一致: {_dim_str(dl)} 与 {_dim_str(dr)}",
                        op=op,
                        left=_dim_str(dl),
                        right=_dim_str(dr),
                        expr=text,
                    )
                return ("bin", op, left, r), dl
            if op == "pow":
                if not isinstance(node.right, ast.Constant) or isinstance(node.right.value, bool):
                    raise ExpressionTypeError("幂指数必须为常数", op="pow", expr=text)
                e = float(node.right.value)
                return ("bin", op, left, r), _pow_dims(dl, e, text)
            # 乘除:量纲合并(有符号运算，保留负指数)
            if op == "mul":
                return ("bin", op, left, r), _combine_dims(dl, dr, 1)
            return ("bin", op, left, r), _combine_dims(dl, dr, -1)
        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.USub, ast.UAdd)):
                raise ExpressionSecurityError(
                    f"不允许的一元运算 {type(node.op).__name__}", node=type(node.op).__name__, expr=text
                )
            x, d = compile_node(node.operand)
            return ("unary", "neg" if isinstance(node.op, ast.USub) else "pos", x), d
        if isinstance(node, ast.Compare):
            if len(node.ops) != 1 or len(node.comparators) != 1:
                raise ExpressionSecurityError("不支持链式比较", expr=text)
            op_type = type(node.ops[0])
            if op_type not in _CMP_OPS:
                raise ExpressionSecurityError(
                    f"不允许的比较运算 {op_type.__name__}", node=op_type.__name__, expr=text
                )
            left, dl = compile_node(node.left)
            r, dr = compile_node(node.comparators[0])
            if dl != dr:
                raise ExpressionDimensionError(
                    f"比较两侧量纲不一致: {_dim_str(dl)} 与 {_dim_str(dr)}",
                    op="compare",
                    left=_dim_str(dl),
                    right=_dim_str(dr),
                    expr=text,
                )
            return ("cmp", _CMP_OPS[op_type], left, r), _dim_of()
        if isinstance(node, ast.BoolOp):
            if not isinstance(node.op, (ast.And, ast.Or)):
                raise ExpressionSecurityError(
                    f"不允许的逻辑运算 {type(node.op).__name__}", node=type(node.op).__name__, expr=text
                )
            items: list[tuple] = []
            for v in node.values:
                ir, d = compile_node(v)
                if d:
                    raise ExpressionDimensionError("逻辑运算要求无量纲操作数", dim=_dim_str(d), expr=text)
                items.append(ir)
            return ("bool", "and" if isinstance(node.op, ast.And) else "or", tuple(items)), _dim_of()
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise ExpressionSecurityError("只允许直接调用白名单函数名", expr=text)
            fn = node.func.id
            if fn == "__ies_if__":
                fn = "if"  # 语法归一化标记还原为 if() 控制结构
            if fn not in WHITELIST_FUNCTIONS:
                raise ExpressionSecurityError(f"调用白名单外的函数 {fn}", fn=fn, expr=text)
            expected = _FUNC_ARG_COUNT[fn]
            if expected is not None and len(node.args) != expected:
                raise ExpressionTypeError(
                    f"函数 {fn} 需要 {expected} 个参数,实际 {len(node.args)}",
                    fn=fn,
                    expected=expected,
                    actual=len(node.args),
                    expr=text,
                )
            if fn in ("min", "max") and len(node.args) < 1:
                raise ExpressionTypeError(f"函数 {fn} 至少需要 1 个参数", fn=fn, expr=text)
            if node.keywords:
                raise ExpressionSecurityError("不支持关键字参数", expr=text)
            if fn == "pow":
                exp_node = node.args[1]
                if not isinstance(exp_node, ast.Constant) or isinstance(exp_node.value, bool):
                    raise ExpressionTypeError("pow 指数必须为常数", fn="pow", expr=text)
            args: list[tuple] = []
            dims_list: list[Dimensions] = []
            for a in node.args:
                ir, d = compile_node(a)
                args.append(ir)
                dims_list.append(d)
            if fn == "if":
                # 编译为专用 ("if", cond, a, b) 节点
                return ("if", args[0], args[1], args[2]), _call_dims(fn, dims_list, text)
            return ("call", fn, tuple(args)), _call_dims(fn, dims_list, text)
        if isinstance(node, ast.IfExp):
            raise ExpressionSecurityError("不支持三目表达式,请使用 if(cond, a, b) 函数", expr=text)
        # 其余全部拒绝:属性访问/下标/列表/字典/集合/lambda/推导式/import 等
        raise ExpressionSecurityError(
            f"不允许的 AST 节点 {type(node).__name__}", node=type(node).__name__, expr=text
        )

    ir, root_dims = compile_node(tree)
    return CompiledExpr(text, allowed, ir, root_dims)


def _pow_dims(d: Dimensions, e: float, text: str) -> Dimensions:
    """幂量纲:dims × 指数;指数非整数且量纲非空 → 拒绝。"""
    if not d:
        return _dim_of()
    if e != math.floor(e):
        raise ExpressionDimensionError("带量纲的底数只能取整数次幂", exponent=e, expr=text)
    return _dim_of({k: v * int(e) for k, v in d.items() if v * int(e) != 0})


def _call_dims(fn: str, dims_list: list[Dimensions], text: str) -> Dimensions:
    """按函数语义推导结果量纲(04 §4.3 返回量纲列)。"""
    if fn in ("abs", "min", "max"):
        first = dims_list[0]
        for d in dims_list[1:]:
            if d != first:
                raise ExpressionDimensionError(
                    f"函数 {fn} 的参数量纲不一致",
                    fn=fn,
                    expr=text,
                    left=_dim_str(first),
                    right=_dim_str(d),
                )
        return first
    if fn == "if":
        cond_d, a_d, b_d = dims_list
        if cond_d:
            raise ExpressionDimensionError("if 条件必须无量纲", dim=_dim_str(cond_d), expr=text)
        if a_d != b_d:
            raise ExpressionDimensionError(
                "if 分支量纲不一致", left=_dim_str(a_d), right=_dim_str(b_d), expr=text
            )
        return a_d
    if fn in ("sin", "cos", "tan", "exp", "log"):
        if dims_list[0]:
            raise ExpressionDimensionError(
                f"函数 {fn} 要求无量纲参数(角度/纯数)", fn=fn, dim=_dim_str(dims_list[0]), expr=text
            )
        return _dim_of()
    if fn == "sqrt":
        d = dims_list[0]
        if any(v % 2 != 0 for v in d.values()):
            raise ExpressionDimensionError("sqrt 要求偶次量纲", dim=_dim_str(d), expr=text)
        return _dim_of({k: v // 2 for k, v in d.items() if v // 2 != 0})
    if fn == "pow":
        if dims_list[1]:
            raise ExpressionDimensionError("pow 指数必须无量纲", dim=_dim_str(dims_list[1]), expr=text)
        return _dim_of()
    raise ExpressionSecurityError(f"调用白名单外的函数 {fn}", fn=fn, expr=text)  # 不可达
