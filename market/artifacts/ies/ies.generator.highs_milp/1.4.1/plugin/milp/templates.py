"""Per-generate technical equation templates (P1-S3).

The public single-relation lowerer remains available. The production project
generator instead compiles modeling AST *structure* once per compatible model
and symbol-role mode, then binds actual constants/series/state per timestep.

This is an internal instruction representation, never a second user-facing
expression language, serialized Bundle schema or persisted cache.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import numpy as np

from .linear import (
    LinearConstraint,
    LinearExpression,
    LoweredRelation,
    LoweringUnsupportedError,
    lower_mutex,
)
from .normalized_input import BinaryNode, MathRelation, NumberNode, RefNode, UnaryNode

# A compact postfix instruction: ("number", float), ("known", identifier),
# ("var", (identifier, time_offset)), ("unary", op), ("binary", op).
Instruction = tuple[str, object]
Key = tuple[str, int]


@dataclass(frozen=True, slots=True)
class ProductCandidate:
    """A compiled conditional mutex; evaluated only after affine failure."""

    factor: tuple[tuple[Instruction, ...], ...]
    left: tuple[Instruction, ...]
    right: tuple[Instruction, ...]


# Coefficient plans contain only known input arithmetic; decision columns
# remain symbolic slots. No instance parameter or point-0 series value is baked
# into a shared structure.
Coeff = tuple
@dataclass(frozen=True, slots=True)
class AffineFormula:
    constant: Coeff
    terms: tuple[tuple[Key, Coeff], ...]


@dataclass(frozen=True, slots=True)
class TechnicalTemplate:
    relation_id: str
    lhs: tuple[Instruction, ...]
    rhs: tuple[Instruction, ...]
    lhs_mutex: ProductCandidate | None
    rhs_mutex: ProductCandidate | None
    refs: tuple[str, ...]
    fast_lhs: AffineFormula | None = None
    fast_rhs: AffineFormula | None = None


@dataclass(frozen=True, slots=True)
class StepConstraintTemplate:
    relation_id: str
    sense: str
    rhs: float
    constant: float
    # (actual instance, interface, coefficient) or scalar planning name.
    ports: tuple[tuple[str, str, float], ...]
    planning: tuple[tuple[str, float], ...]


def _is_known(node: object, roles: Mapping[str, str]) -> bool:
    if isinstance(node, NumberNode):
        return True
    if isinstance(node, RefNode):
        return node.offset == 0 and roles[node.name] == "known"
    if isinstance(node, UnaryNode):
        return _is_known(node.operand, roles)
    if isinstance(node, BinaryNode):
        return _is_known(node.left, roles) and _is_known(node.right, roles)
    return False


def _instructions(node: object, roles: Mapping[str, str]) -> tuple[Instruction, ...]:
    out: list[Instruction] = []

    def visit(expr: object) -> None:
        if isinstance(expr, NumberNode):
            out.append(("number", expr.value))
        elif isinstance(expr, RefNode):
            mode = roles.get(expr.name)
            if mode is None:
                raise LoweringUnsupportedError(f"未知符号: {expr.name!r}")
            if mode == "known":
                if expr.offset != 0:
                    raise LoweringUnsupportedError(
                        f"常量 {expr.name!r} 不得带时间索引 [t{expr.offset:+d}]"
                    )
                out.append(("known", expr.name))
            else:
                out.append(("var", (expr.name, expr.offset)))
        elif isinstance(expr, UnaryNode):
            visit(expr.operand)
            out.append(("unary", expr.op))
        elif isinstance(expr, BinaryNode):
            visit(expr.left)
            visit(expr.right)
            out.append(("binary", expr.op))
        else:
            raise LoweringUnsupportedError(
                f"不支持的 AST 节点 {type(expr).__name__}"
            )
    visit(node)
    return tuple(out)


def _mutex_product(
    root: object, roles: Mapping[str, str],
) -> ProductCandidate | None:
    scalars: list[tuple[Instruction, ...]] = []
    expr = root
    while isinstance(expr, BinaryNode) and expr.op == "*":
        if _is_known(expr.left, roles):
            scalars.append(_instructions(expr.left, roles))
            expr = expr.right
        elif _is_known(expr.right, roles):
            scalars.append(_instructions(expr.right, roles))
            expr = expr.left
        else:
            break
    if not (isinstance(expr, BinaryNode) and expr.op == "*"):
        return None
    return ProductCandidate(
        tuple(scalars),
        _instructions(expr.left, roles),
        _instructions(expr.right, roles),
    )



class _GeneralBinding(Exception):
    """An affine structure needs the compiled generic instruction binder."""


def _op(operation: str, *args: Coeff) -> Coeff:
    return (operation, *args)


def _formula(node: object, roles: Mapping[str, str]) -> AffineFormula:
    """Partial evaluate structure into decision slots with live coefficient plans."""
    if isinstance(node, NumberNode):
        return AffineFormula(("num", float(node.value)), ())
    if isinstance(node, RefNode):
        if roles[node.name] == "known":
            if node.offset:
                raise LoweringUnsupportedError(
                    f"常量 {node.name!r} 不得带时间索引 [t{node.offset:+d}]"
                )
            return AffineFormula(("ref", node.name), ())
        return AffineFormula(("num", 0.0),
                             (((node.name, node.offset), ("num", 1.0)),))
    if isinstance(node, UnaryNode):
        inner = _formula(node.operand, roles)
        if node.op == "+":
            return inner
        if node.op == "-":
            return AffineFormula(
                _op("neg", inner.constant),
                tuple((key, _op("neg", coeff)) for key, coeff in inner.terms),
            )
        raise _GeneralBinding()
    if not isinstance(node, BinaryNode):
        raise _GeneralBinding()
    left = _formula(node.left, roles)
    right = _formula(node.right, roles)
    if node.op in ("+", "-"):
        terms = dict(left.terms)
        for key, coeff in right.terms:
            if node.op == "-":
                coeff = _op("neg", coeff)
            terms[key] = _op("add", terms[key], coeff) if key in terms else coeff
        return AffineFormula(
            _op("add" if node.op == "+" else "sub", left.constant, right.constant),
            tuple(sorted(terms.items())),
        )
    if node.op == "*":
        if left.terms and right.terms:
            raise _GeneralBinding()
        variable, scalar = (left, right) if left.terms else (right, left)
        return AffineFormula(
            _op("mul", variable.constant, scalar.constant),
            tuple((key, _op("mul", coeff, scalar.constant))
                  for key, coeff in variable.terms),
        )
    if node.op == "/":
        if right.terms:
            raise _GeneralBinding()
        return AffineFormula(
            _op("div", left.constant, right.constant),
            tuple((key, _op("div", coeff, right.constant))
                  for key, coeff in left.terms),
        )
    if node.op == "^":
        if not left.terms and not right.terms:
            return AffineFormula(_op("pow", left.constant, right.constant), ())
        # A proven numeric exponent is the only symbolic power that is affine.
        if not right.terms and right.constant == ("num", 1.0):
            return left
        if not right.terms and right.constant == ("num", 0.0):
            # The original lowerer evaluates the *entire* base before it
            # applies x**0. Dropping the base also drops mandatory divide-by-
            # zero, invalid domain and non-affine errors in later steps.
            # Use the same compiled instruction interpreter for this case.
            raise _GeneralBinding()
        raise _GeneralBinding()
    raise _GeneralBinding()


def _try_formula(node: object, roles: Mapping[str, str]) -> AffineFormula | None:
    try:
        return _formula(node, roles)
    except _GeneralBinding:
        return None


def _coefficient(expr: Coeff, values: Mapping[str, float],
                 cache: dict[Coeff, float], where: str) -> float:
    if expr in cache:
        return cache[expr]
    tag = expr[0]
    if tag == "num":
        value = expr[1]
    elif tag == "ref":
        value = values[expr[1]]
    elif tag == "neg":
        value = -_coefficient(expr[1], values, cache, where)
    else:
        left = _coefficient(expr[1], values, cache, where)
        right = _coefficient(expr[2], values, cache, where)
        if tag == "add":
            value = left + right
        elif tag == "sub":
            value = left - right
        elif tag == "mul":
            value = left * right
        elif tag == "div":
            if right == 0:
                raise LoweringUnsupportedError(f"{where}除零")
            # Same order as the existing affine lowerer: multiply every
            # affine coefficient by the reciprocal of the known denominator.
            value = left * (1.0 / right)
        elif tag == "pow":
            try:
                value = math.pow(left, right)
            except (ValueError, OverflowError):
                raise LoweringUnsupportedError(f"{where}常数幂定义域/溢出") from None
        else:
            raise RuntimeError(f"unknown coefficient plan: {tag}")
    if not math.isfinite(value):
        raise LoweringUnsupportedError(f"{where}系数或常数非有限")
    cache[expr] = value
    return value


def _bind_formula(
    formula: AffineFormula, known: Mapping[str, float],
    cache: dict[Coeff, float], *, step: int,
    initial: Mapping[str, float | LinearExpression], where: str,
) -> _Affine:
    """Apply only live known coefficients; no per-step AST or symbol-table copy."""
    result = _Affine(_coefficient(formula.constant, known, cache, where), {})
    for (name, offset), plan in formula.terms:
        coeff = _coefficient(plan, known, cache, where)
        if coeff == 0:
            continue
        if offset < -1:
            raise LoweringUnsupportedError(
                f"{where}{name!r} 的 [t{offset:+d}] 超出首版能力"
            )
        if offset == -1 and step == 0:
            if name not in initial:
                raise LoweringUnsupportedError(f"{where}状态 {name!r} 首步缺少初值")
            entry = initial[name]
            if isinstance(entry, LinearExpression):
                result.constant += coeff * entry.constant
                for key, amount in entry.terms:
                    result.add_term(key, coeff * amount)
            else:
                result.constant += coeff * float(entry)
        else:
            result.add_term((name, offset), coeff)
    return result.checked(where)


def _bind_compiled_expression(
    code: tuple[Instruction, ...], formula: AffineFormula | None, *,
    step: int, known: Mapping[str, float],
    initial: Mapping[str, float | LinearExpression], where: str,
    cache: dict[Coeff, float],
) -> _Affine:
    """The ONLY modeling arithmetic/binding entry for public and project IR."""
    if formula is not None:
        return _bind_formula(
            formula, known, cache, step=step, initial=initial, where=where,
        )
    return _evaluate(code, step=step, known=known, initial=initial, where=where)


def lower_compiled_expression(
    node: object, symbols: Mapping[str, tuple], *,
    step: int = 0,
    initial: Mapping[str, float | LinearExpression] | None = None,
) -> LinearExpression:
    """Standalone public expression adapter over the production binding core.

    Compiling for this single call does not reintroduce any per-step
    compilation into production: ProjectBuilder uses its existing saved plans.
    """
    roles = {
        name: ("known" if entry[0] == "const" else "var")
        for name, entry in symbols.items()
    }
    code = _instructions(node, roles)
    formula = _try_formula(node, roles)
    known = {k: v[1] for k, v in symbols.items() if v[0] == "const"}
    bound = _bind_compiled_expression(
        code, formula, step=step, known=known, initial=initial or {},
        where="表达式", cache={},
    )
    return LinearExpression(tuple(bound.terms.items()), bound.constant)


def _eval_coeff_vectorized(
    expr: Coeff,
    constants: Mapping[str, float],
    series_arrays: Mapping[str, np.ndarray],
    cache: dict[Coeff, float | np.ndarray],
) -> float | np.ndarray | None:
    """Evaluate a compiled ``Coeff`` plan over scalar constants and 1-D series arrays.

    Preserves the exact ``left * (1.0 / right)`` division order of ``_coefficient``.
    Returns ``None`` on division by zero, domain error, or non-finite values so the
    caller falls back to exact per-step scalar binding (preserving exact diagnostics).
    """
    if expr in cache:
        return cache[expr]
    tag = expr[0]
    if tag == "num":
        val: float | np.ndarray = float(expr[1])
    elif tag == "ref":
        name = expr[1]
        if name in series_arrays:
            val = series_arrays[name]
        else:
            val = float(constants[name])
    elif tag == "neg":
        inner = _eval_coeff_vectorized(expr[1], constants, series_arrays, cache)
        if inner is None:
            return None
        val = -inner
    else:
        left = _eval_coeff_vectorized(expr[1], constants, series_arrays, cache)
        if left is None:
            return None
        right = _eval_coeff_vectorized(expr[2], constants, series_arrays, cache)
        if right is None:
            return None
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            if tag == "add":
                val = left + right
            elif tag == "sub":
                val = left - right
            elif tag == "mul":
                val = left * right
            elif tag == "div":
                if isinstance(right, np.ndarray):
                    if bool(np.any(right == 0.0)):
                        return None
                    val = left * (1.0 / right)
                else:
                    if right == 0.0:
                        return None
                    val = left * (1.0 / right)
            elif tag == "pow":
                if isinstance(left, np.ndarray) or isinstance(right, np.ndarray):
                    val = np.power(left, right)
                else:
                    try:
                        val = math.pow(left, right)
                    except (ValueError, OverflowError):
                        return None
            else:
                return None
    if isinstance(val, np.ndarray):
        if not bool(np.all(np.isfinite(val))):
            return None
    else:
        if not math.isfinite(val):
            return None
    cache[expr] = val
    return val


def eval_affine_diff_vectorized(
    template: TechnicalTemplate,
    constants: Mapping[str, float],
    series_arrays: Mapping[str, np.ndarray],
) -> tuple[float | np.ndarray, list[tuple[Key, float | np.ndarray]]] | None:
    """Evaluate ``fast_lhs - fast_rhs`` for steps ``1..count-1`` in vectorized NumPy.

    Returns ``(const_val_or_arr, [(key, coeff_val_or_arr), ...])`` or ``None`` if the
    template is not directly vectorizable (non-affine, ``offset < -1``, or arithmetic error).
    """
    fast_lhs = template.fast_lhs
    fast_rhs = template.fast_rhs
    if fast_lhs is None or fast_rhs is None:
        return None
    for (_nm, off), _plan in fast_lhs.terms:
        if off < -1:
            return None
    for (_nm, off), _plan in fast_rhs.terms:
        if off < -1:
            return None

    cache: dict[Coeff, float | np.ndarray] = {}
    lhs_const = _eval_coeff_vectorized(fast_lhs.constant, constants, series_arrays, cache)
    if lhs_const is None:
        return None
    rhs_const = _eval_coeff_vectorized(fast_rhs.constant, constants, series_arrays, cache)
    if rhs_const is None:
        return None
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        diff_const = lhs_const - rhs_const
    if isinstance(diff_const, np.ndarray):
        if not bool(np.all(np.isfinite(diff_const))):
            return None
    elif not math.isfinite(diff_const):
        return None

    term_map: dict[Key, float | np.ndarray] = {}
    for key, plan in fast_lhs.terms:
        cv = _eval_coeff_vectorized(plan, constants, series_arrays, cache)
        if cv is None:
            return None
        if not isinstance(cv, np.ndarray) and cv == 0.0:
            continue
        if key in term_map:
            with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                term_map[key] = term_map[key] + cv
        else:
            term_map[key] = cv

    for key, plan in fast_rhs.terms:
        cv = _eval_coeff_vectorized(plan, constants, series_arrays, cache)
        if cv is None:
            return None
        if not isinstance(cv, np.ndarray) and cv == 0.0:
            continue
        neg_cv = -cv
        if key in term_map:
            with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                term_map[key] = term_map[key] + neg_cv
        else:
            term_map[key] = neg_cv

    out_terms: list[tuple[Key, float | np.ndarray]] = []
    for key in sorted(term_map):
        val = term_map[key]
        if isinstance(val, np.ndarray):
            if not bool(np.all(np.isfinite(val))):
                return None
            if not bool(np.any(val != 0.0)):
                continue
        else:
            if not math.isfinite(val):
                return None
            if val == 0.0:
                continue
        out_terms.append((key, val))
    return diff_const, out_terms


def compile_technical(
    relation: MathRelation, roles: Mapping[str, str],
) -> TechnicalTemplate:
    """Inspect modeling AST once; no instance property or series values captured."""
    lhs = relation.ast.lhs_root
    rhs = relation.ast.rhs_root
    return TechnicalTemplate(
        relation_id=relation.id,
        lhs=_instructions(lhs, roles),
        rhs=_instructions(rhs, roles),
        lhs_mutex=_mutex_product(lhs, roles),
        rhs_mutex=_mutex_product(rhs, roles),
        refs=tuple(sorted(roles)),
        fast_lhs=_try_formula(lhs, roles),
        fast_rhs=_try_formula(rhs, roles),
    )


@dataclass(slots=True)
class _Affine:
    constant: float
    terms: dict[Key, float]

    def add_term(self, key: Key, coeff: float) -> None:
        total = self.terms.get(key, 0.0) + coeff
        if total == 0:
            self.terms.pop(key, None)
        else:
            self.terms[key] = total

    def scaled(self, factor: float) -> _Affine:
        return _Affine(self.constant * factor, {
            key: coeff * factor for key, coeff in self.terms.items()
            if coeff * factor != 0.0
        })

    def checked(self, location: str) -> _Affine:
        if not math.isfinite(self.constant) or any(
            not math.isfinite(v) for v in self.terms.values()
        ):
            raise LoweringUnsupportedError(f"{location}系数或常数非有限")
        return self


def _evaluate(
    code: tuple[Instruction, ...], *, step: int,
    known: Mapping[str, float], initial: Mapping[str, float | LinearExpression],
    where: str,
) -> _Affine:
    """Evaluate precompiled instructions, not modeling AST or a copied symbol map."""
    stack: list[_Affine] = []
    for op, value in code:
        if op == "number":
            stack.append(_Affine(float(value), {}))
        elif op == "known":
            stack.append(_Affine(float(known[value]), {}))
        elif op == "var":
            name, offset = value
            if offset < -1:
                raise LoweringUnsupportedError(
                    f"{where}{name!r} 的 [t{offset:+d}] 超出首版能力"
                )
            if offset == -1 and step == 0:
                if name not in initial:
                    raise LoweringUnsupportedError(f"{where}状态 {name!r} 首步缺少初值")
                start = initial[name]
                if isinstance(start, LinearExpression):
                    acc = _Affine(start.constant, {})
                    for key, coeff in start.terms:
                        acc.add_term(key, coeff)
                    stack.append(acc)
                else:
                    stack.append(_Affine(float(start), {}))
            else:
                stack.append(_Affine(0.0, {(name, offset): 1.0}))
        elif op == "unary":
            node = stack.pop()
            if value == "-":
                stack.append(node.scaled(-1.0))
            elif value == "+":
                stack.append(node)
            else:
                raise LoweringUnsupportedError(f"{where}不支持一元运算 {value!r}")
        elif op == "binary":
            right = stack.pop()
            left = stack.pop()
            if value == "+" or value == "-":
                if value == "-":
                    right = right.scaled(-1.0)
                left.constant += right.constant
                for key, coeff in right.terms.items():
                    left.add_term(key, coeff)
                result = left
            elif value == "*":
                if left.terms and right.terms:
                    raise LoweringUnsupportedError(f"{where}变量×变量超出首版能力")
                if not left.terms:
                    result = right.scaled(left.constant)
                else:
                    result = left.scaled(right.constant)
            elif value == "/":
                if right.terms:
                    raise LoweringUnsupportedError(f"{where}变量作除数超出首版能力")
                if right.constant == 0:
                    raise LoweringUnsupportedError(f"{where}除零")
                result = left.scaled(1.0 / right.constant)
            elif value == "^":
                if not left.terms and not right.terms:
                    try:
                        power = math.pow(left.constant, right.constant)
                    except (ValueError, OverflowError):
                        raise LoweringUnsupportedError(f"{where}常数幂定义域/溢出") from None
                    result = _Affine(power, {})
                elif left.terms and not right.terms and right.constant == 1:
                    result = left
                elif left.terms and not right.terms and right.constant == 0:
                    result = _Affine(1.0, {})
                else:
                    raise LoweringUnsupportedError(f"{where}非常数幂超出首版能力")
            else:
                raise LoweringUnsupportedError(f"{where}不支持运算 {value!r}")
            stack.append(result.checked(where))
    if len(stack) != 1:
        raise RuntimeError("invalid compiler instruction stack")
    return stack[0].checked(where)


def resolve_mutex_pair(
    template: TechnicalTemplate,
    *,
    step: int,
    known: Mapping[str, float],
    initial: Mapping[str, float | LinearExpression],
    where: str,
) -> tuple[tuple[str, int], tuple[str, int]] | None:
    """Resolve a compiled ``c * x * y = 0`` template into its ``(x_key, y_key)`` pair.

    Returns ``None`` when the scalar factor evaluates to zero (tautology) or when
    the template is not a mutex relation. Raises ``LoweringUnsupportedError`` if
    the template is malformed.
    """
    cache: dict[Coeff, float] = {}
    try:
        lhs = _bind_compiled_expression(
            template.lhs, template.fast_lhs, step=step, known=known,
            initial=initial, where=where, cache=cache,
        )
    except LoweringUnsupportedError as exc:
        lhs = exc.with_traceback(None)
    try:
        rhs = _bind_compiled_expression(
            template.rhs, template.fast_rhs, step=step, known=known,
            initial=initial, where=where, cache=cache,
        )
    except LoweringUnsupportedError as exc:
        rhs = exc.with_traceback(None)
    lhs_ok, rhs_ok = isinstance(lhs, _Affine), isinstance(rhs, _Affine)
    if lhs_ok and rhs_ok:
        return None
    if not lhs_ok and not rhs_ok:
        raise lhs
    if (lhs_ok and lhs.terms) or (rhs_ok and rhs.terms):
        raise rhs if isinstance(rhs, LoweringUnsupportedError) else lhs
    constant_side = lhs if lhs_ok else rhs
    if constant_side.constant != 0.0:
        raise LoweringUnsupportedError(f"{where}非零常数侧无法与乘积配对")
    candidate = template.rhs_mutex if lhs_ok else template.lhs_mutex
    if candidate is None:
        raise rhs if isinstance(rhs, LoweringUnsupportedError) else lhs
    factor = 1.0
    for code in candidate.factor:
        item = _evaluate(code, step=step, known=known, initial=initial, where=where)
        if item.terms:
            raise LoweringUnsupportedError(f"{where}互斥系数不是已知量")
        factor *= item.constant
    if factor == 0:
        return None
    x = _evaluate(candidate.left, step=step, known=known, initial=initial, where=where)
    y = _evaluate(candidate.right, step=step, known=known, initial=initial, where=where)
    if not x.terms or not y.terms:
        raise LoweringUnsupportedError(f"{where}互斥因子不是单变量")
    if (x.constant != 0 or y.constant != 0
            or len(x.terms) != 1 or len(y.terms) != 1):
        raise LoweringUnsupportedError(f"{where}互斥因子不是单变量")
    (x_key, x_coeff), = x.terms.items()
    (y_key, y_coeff), = y.terms.items()
    if x_coeff == 0 or y_coeff == 0:
        return None
    return x_key, y_key


def bind_technical(
    template: TechnicalTemplate, *, instance: str, step: int,
    known: Mapping[str, float], initial: Mapping[str, float | LinearExpression],
    bound: Mapping[str, tuple[float | None, float | None]],
    affine_column: Callable[[Key], Key] | None = None,
    affine_row_name: str | None = None,
    affine_sink: Callable[[tuple[tuple[Key, float], ...], float], None] | None = None,
) -> LoweredRelation:
    """Bind with the shared compiler; optionally emit a final-column affine row.

    ProjectBuilder passes a column-slot resolver only for the affine branch:
    this avoids allocating local LinearExpression/LinearConstraint objects
    that would immediately be discarded during LP qualification.  Public
    single-relation callers omit it and retain the existing local-key IR.
    Analysis can consume the same sorted coefficients through affine_sink,
    retaining compact numeric rows instead of per-step nested DTOs.

    A conditional mutex still returns the exact *local* lower_mutex IR, with
    auxiliary variables, to be qualified by the existing project emitter.
    """
    where = f"关系 {template.relation_id!r} 实例 {instance!r} step {step}: "
    cache: dict[Coeff, float] = {}
    try:
        lhs = _bind_compiled_expression(
            template.lhs, template.fast_lhs, step=step, known=known,
            initial=initial, where=where, cache=cache,
        )
    except LoweringUnsupportedError as exc:
        # This is a candidate failure, not a published error. Retaining its
        # traceback creates a frame cycle that also retains the caller's model.
        lhs = exc.with_traceback(None)
    try:
        rhs = _bind_compiled_expression(
            template.rhs, template.fast_rhs, step=step, known=known,
            initial=initial, where=where, cache=cache,
        )
    except LoweringUnsupportedError as exc:
        rhs = exc.with_traceback(None)
    if isinstance(lhs, _Affine) and isinstance(rhs, _Affine):
        lhs.constant -= rhs.constant
        for key, coeff in rhs.terms.items():
            lhs.add_term(key, -coeff)
        diff = lhs.checked(where)
        if not diff.terms:
            if diff.constant == 0:
                return LoweredRelation()
            raise LoweringUnsupportedError(
                f"{where}恒假（常数 {diff.constant}≠0）"
            )
        # Preserve local-key order before projection. The final expression
        # performs its own global-key sort and validation exactly once; the
        # former local DTO plus a second sorted global DTO are unnecessary.
        ordered = sorted(diff.terms.items())
        if affine_column is None:
            terms = tuple(ordered)
        else:
            terms = tuple((affine_column(key), coeff) for key, coeff in ordered)
        if affine_sink is not None:
            # Analysis owns compact numeric rows. Use this same arithmetic
            # and stable projected-key order without allocating DTOs for
            # every time slot. The final consumer can recover the exact row.
            affine_sink(tuple(sorted(terms, key=lambda item: item[0])), diff.constant)
            return LoweredRelation()
        return LoweredRelation(constraints=(
            LinearConstraint(
                affine_row_name or template.relation_id,
                LinearExpression(terms, diff.constant),
                sense="eq", rhs=0.0,
            ),
        ))
    lhs_ok, rhs_ok = isinstance(lhs, _Affine), isinstance(rhs, _Affine)
    if not lhs_ok and not rhs_ok:
        raise lhs
    if (lhs_ok and lhs.terms) or (rhs_ok and rhs.terms):
        raise rhs if isinstance(rhs, LoweringUnsupportedError) else lhs
    constant_side = lhs if lhs_ok else rhs
    if constant_side.constant != 0.0:
        raise LoweringUnsupportedError(f"{where}非零常数侧无法与乘积配对")
    candidate = template.rhs_mutex if lhs_ok else template.lhs_mutex
    if candidate is None:
        raise rhs if isinstance(rhs, LoweringUnsupportedError) else lhs
    factor = 1.0
    for code in candidate.factor:
        item = _evaluate(code, step=step, known=known, initial=initial, where=where)
        if item.terms:
            raise LoweringUnsupportedError(f"{where}互斥系数不是已知量")
        factor *= item.constant
    if factor == 0:
        return LoweredRelation()
    x = _evaluate(candidate.left, step=step, known=known, initial=initial, where=where)
    y = _evaluate(candidate.right, step=step, known=known, initial=initial, where=where)
    if not x.terms or not y.terms:
        raise LoweringUnsupportedError(f"{where}互斥因子不是单变量")
    if (x.constant != 0 or y.constant != 0
            or len(x.terms) != 1 or len(y.terms) != 1):
        raise LoweringUnsupportedError(f"{where}互斥因子不是单变量")
    (x_key, x_coeff), = x.terms.items()
    (y_key, y_coeff), = y.terms.items()
    if x_coeff == 0 or y_coeff == 0:
        return LoweredRelation()
    # Bounds are the actual declarations reported by the S2 analysis view;
    # the precise zero-box, positive-lower-bound, and finite-bound cases
    # remain in lower_mutex.
    bindings = {name: ("var", *bound[name]) for name in (x_key[0], y_key[0])}
    lowered = lower_mutex(template.relation_id, x_key, y_key, bindings)
    if affine_column is not None and lowered.constraints and not lowered.variables:
        projected = tuple(
            LinearConstraint(
                f"{affine_row_name}__{row.name.removeprefix(f'{template.relation_id}__')}"
                if affine_row_name else row.name,
                LinearExpression(
                    tuple((affine_column(key), coeff) for key, coeff in row.expression.terms),
                    row.expression.constant,
                ),
                sense=row.sense,
                rhs=row.rhs,
            )
            for row in lowered.constraints
        )
        return LoweredRelation(constraints=projected)
    return lowered


def compile_step_constraint(
    relation_id: str, expression: LinearExpression, sense: str, rhs: float,
    references: Mapping[str, Mapping[str, str]], planning: frozenset[str],
) -> StepConstraintTemplate:
    """Resolve aliases once to existing actual port identities and scalar plans."""
    ports: list[tuple[str, str, float]] = []
    scalars: list[tuple[str, float]] = []
    for (name, offset), coeff in expression.terms:
        if offset:
            raise LoweringUnsupportedError(
                f"step relation {relation_id!r} has an unsupported offset"
            )
        if name in references:
            target = references[name]
            ports.append((target["instance"], target["interface"], coeff))
        elif name in planning:
            scalars.append((name, coeff))
        else:
            raise LoweringUnsupportedError(
                f"step relation {relation_id!r}: unknown symbol {name!r}"
            )
    return StepConstraintTemplate(
        relation_id, sense, rhs, expression.constant, tuple(ports), tuple(scalars),
    )
