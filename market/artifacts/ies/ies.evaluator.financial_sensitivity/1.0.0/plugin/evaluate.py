"""Official `ies.evaluator.financial_sensitivity@1.0.0` evaluator CLI (zero SDK).

Recomputes the complete forward tax engine (VAT credit pools, surtaxes, depreciation
tax shields, corporate income tax & loss carryforwards, salvage recoveries, after-tax
NPV and IRR) in memory over pre-aggregated base quantities from fixed sizing and
baseline dispatch flows.

Supports:
- Single-task mode (default zero-config 4-factor sweep) and optional dual-task
  incremental mode (enforcing strict original discount-rate, currency, and horizon
  parity, bypassing legacy declared-baseline subtraction to prevent double-differencing).
- Strict perturbation scale isolation (`%` vs `pp`), carrier-level uniform shifts,
  and fine-grained `slot -> device -> item -> property / port_component` perturbations.
- True bidirectional `tornado` chart (no 3rd `max_npv_swing` bar), 3-basis spider
  charts (`NPV`, `Delta NPV`, relative `%` change with near-zero `null`), and 2D
  `heatmap` (`Energy Price % x CAPEX %`).
- Breakeven solver (`NPV = 0` or `IRR >= 0%`) separating 6-state single-point IRR
  enum from 2-orthogonal-field scan status, detecting off-grid tangency points via
  golden-section refinement, and refusing to interpolate across unevaluable intervals.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from _ies_shared.forward_evaluator import (
    ForwardFinanceBase,
    ScenarioEvaluation,
    evaluate_flows_incremental,
)

PLUGIN_REF = "ies.evaluator.financial_sensitivity@1.0.0"

DEFAULT_CAPEX_DELTAS_PCT: tuple[float, ...] = (-20.0, -10.0, 0.0, 10.0, 20.0)
DEFAULT_OM_DELTAS_PCT: tuple[float, ...] = (-20.0, -10.0, 0.0, 10.0, 20.0)
DEFAULT_ENERGY_PRICE_DELTAS_PCT: tuple[float, ...] = (-20.0, -10.0, 0.0, 10.0, 20.0)
DEFAULT_DISCOUNT_RATE_DELTAS_PP: tuple[float, ...] = (-2.0, -1.0, 0.0, 1.0, 2.0)
DEFAULT_NEAR_ZERO_NPV = 1e-6

IRR_STATES: frozenset[str] = frozenset(
    {"normal", "no_solution", "multiple", "degenerate", "out_of_domain", "numeric_failure"}
)

_ALLOWED_PARAM_KEYS = frozenset(
    {
        "capex_deltas_pct",
        "om_deltas_pct",
        "energy_price_deltas_pct",
        "discount_rate_deltas_pp",
        "near_zero_npv_threshold",
        "target_irr_pct",
        "carrier_deltas_pct",
        "item_perturbations",
        "breakeven",
    }
)

_FACTOR_META: tuple[tuple[str, dict[str, str], str, str], ...] = (
    (
        "energy_price",
        {"zh-CN": "能源价格（含需量费）", "en-US": "Energy Price (incl. Demand)"},
        "Energy Price / 能源价格",
        "%",
    ),
    (
        "capex",
        {"zh-CN": "建设造价（CAPEX）", "en-US": "Construction CAPEX"},
        "CAPEX / 建设造价",
        "%",
    ),
    (
        "om",
        {"zh-CN": "运维费用（O&M）", "en-US": "Maintenance / O&M"},
        "O&M / 运维费用",
        "%",
    ),
    (
        "discount_rate",
        {"zh-CN": "折现率", "en-US": "Discount Rate"},
        "Discount Rate / 折现率",
        "pp",
    ),
)

_CAVEAT_ZH = (
    "固定装机与基准逐时调度流量不变，在完整前向财税引擎下重算各扰动档位的增值税抵扣池、附加税、"
    "折旧税盾、企业所得税与税后 NPV/IRR；当能源调价跨过不同热源或购能通道的边际成本切换阈值时，"
    "请使用配方 1（锁死规划变量上下界重调度）复核。"
)
_CAVEAT_EN = (
    "Holds equipment sizing and baseline hourly dispatch flows fixed while recomputing full forward "
    "VAT pools, surtaxes, depreciation tax shields, corporate income tax, after-tax NPV, and IRR. "
    "When tariff shifts cross marginal-cost dispatch switching thresholds, re-solve using Recipe 1 "
    "(locked-capacity re-dispatch)."
)
_STATIC_BASE_ZH = (
    "当前单任务原绑定静态 declared 基准，扰动重算时该静态基准现金流未随调价或调造价变化。"
)
_STATIC_BASE_EN = (
    "Single-task run uses a legacy static declared baseline that did not vary with perturbations."
)
_GOLDEN_RATIO = (math.sqrt(5.0) - 1.0) / 2.0


@dataclass(frozen=True, slots=True)
class _ScenarioOutcome:
    result: ScenarioEvaluation | None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class _ItemSpec:
    slot: str
    kind: str
    instance_id: str
    item_id: str | None
    interface_id: str | None
    prop: str | None
    label: str
    deltas_pct: tuple[float, ...]


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _parse_grid(
    raw: Any,
    *,
    name: str,
    default: Sequence[float],
    min_value: float,
    max_value: float,
) -> tuple[float, ...]:
    seq = default if raw is None else raw
    if not isinstance(seq, Sequence) or isinstance(seq, (str, bytes)):
        raise ValueError(f"parameter {name!r} must be a numeric array")
    values: list[float] = []
    for idx, item in enumerate(seq):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(f"parameter {name}[{idx}] must be a finite number")
        val = float(item)
        if not math.isfinite(val):
            raise ValueError(f"parameter {name}[{idx}] must be finite")
        if val < min_value or val > max_value:
            raise ValueError(
                f"parameter {name}[{idx}]={val} out of range [{min_value}, {max_value}]"
            )
        values.append(0.0 if val == 0.0 else val)
    deduped = tuple(sorted(set(values)))
    if len(deduped) < 2:
        raise ValueError(f"parameter {name!r} must contain at least 2 distinct values")
    if len(deduped) > 21:
        raise ValueError(f"parameter {name!r} must contain at most 21 values")
    return deduped


def _load_params(work_in: Path) -> dict[str, Any]:
    param_path = work_in / "parameters.json"
    raw = _read_json(param_path) if param_path.is_file() else {}
    if not isinstance(raw, Mapping):
        raise ValueError("parameters.json must be a JSON object")
    unknown = sorted(set(raw) - _ALLOWED_PARAM_KEYS)
    if unknown:
        raise ValueError(f"Unknown parameters for {PLUGIN_REF}: {unknown!r}")

    near_zero = float(raw.get("near_zero_npv_threshold", DEFAULT_NEAR_ZERO_NPV))
    if not math.isfinite(near_zero) or near_zero < 0.0:
        raise ValueError("parameter 'near_zero_npv_threshold' must be >= 0")

    target_irr_pct = _parse_non_negative_number(
        raw.get("target_irr_pct"), "target_irr_pct", default=0.0
    )

    carrier_raw = raw.get("carrier_deltas_pct") or ()
    carrier_grids: dict[str, tuple[float, ...]] = {}
    if isinstance(carrier_raw, Mapping):
        for cname, cvals in sorted(carrier_raw.items()):
            carrier_grids[str(cname)] = _parse_grid(
                cvals,
                name=f"carrier_deltas_pct.{cname}",
                default=DEFAULT_ENERGY_PRICE_DELTAS_PCT,
                min_value=-95.0,
                max_value=500.0,
            )
    elif isinstance(carrier_raw, Sequence) and not isinstance(carrier_raw, (str, bytes)):
        for idx, entry in enumerate(carrier_raw):
            if not isinstance(entry, Mapping):
                raise ValueError(f"carrier_deltas_pct[{idx}] must be an object")
            cname = str(entry["carrier"])
            carrier_grids[cname] = _parse_grid(
                entry.get("deltas_pct"),
                name=f"carrier_deltas_pct[{idx}].deltas_pct",
                default=DEFAULT_ENERGY_PRICE_DELTAS_PCT,
                min_value=-95.0,
                max_value=500.0,
            )
    else:
        raise ValueError("parameter 'carrier_deltas_pct' must be an array")

    item_specs: list[_ItemSpec] = []
    for idx, entry in enumerate(raw.get("item_perturbations") or ()):
        if not isinstance(entry, Mapping):
            raise ValueError(f"item_perturbations[{idx}] must be an object")
        slot = str(entry.get("slot") or "candidate")
        if slot not in ("candidate", "baseline"):
            raise ValueError(f"item_perturbations[{idx}].slot invalid: {slot!r}")
        kind = str(entry["kind"])
        if kind not in ("construction", "maintenance", "energy_tariff", "max_capacity"):
            raise ValueError(f"item_perturbations[{idx}].kind invalid: {kind!r}")
        inst = str(entry["instance_id"])
        item_id = str(entry["item_id"]) if entry.get("item_id") else None
        iface = str(entry["interface_id"]) if entry.get("interface_id") else None
        prop = str(entry["property"]) if entry.get("property") else None
        default_label = ".".join(p for p in (slot, kind, inst, item_id or iface, prop) if p)
        label = str(entry.get("label") or default_label)
        deltas = _parse_grid(
            entry.get("deltas_pct"),
            name=f"item_perturbations[{idx}].deltas_pct",
            default=DEFAULT_CAPEX_DELTAS_PCT,
            min_value=-95.0,
            max_value=500.0,
        )
        item_specs.append(
            _ItemSpec(
                slot=slot,
                kind=kind,
                instance_id=inst,
                item_id=item_id,
                interface_id=iface,
                prop=prop,
                label=label,
                deltas_pct=deltas,
            )
        )

    breakeven = raw.get("breakeven")
    if breakeven is not None and not isinstance(breakeven, Mapping):
        raise ValueError("parameter 'breakeven' must be an object")

    return {
        "capex_deltas_pct": _parse_grid(
            raw.get("capex_deltas_pct"),
            name="capex_deltas_pct",
            default=DEFAULT_CAPEX_DELTAS_PCT,
            min_value=-95.0,
            max_value=500.0,
        ),
        "om_deltas_pct": _parse_grid(
            raw.get("om_deltas_pct"),
            name="om_deltas_pct",
            default=DEFAULT_OM_DELTAS_PCT,
            min_value=-95.0,
            max_value=500.0,
        ),
        "energy_price_deltas_pct": _parse_grid(
            raw.get("energy_price_deltas_pct"),
            name="energy_price_deltas_pct",
            default=DEFAULT_ENERGY_PRICE_DELTAS_PCT,
            min_value=-95.0,
            max_value=500.0,
        ),
        "discount_rate_deltas_pp": _parse_grid(
            raw.get("discount_rate_deltas_pp"),
            name="discount_rate_deltas_pp",
            default=DEFAULT_DISCOUNT_RATE_DELTAS_PP,
            min_value=-50.0,
            max_value=100.0,
        ),
        "near_zero_npv_threshold": near_zero,
        "target_irr_pct": target_irr_pct,
        "carrier_deltas_pct": carrier_grids,
        "item_perturbations": tuple(item_specs),
        "breakeven": breakeven,
    }


def _fmt_signed(value: float) -> str:
    if abs(value) < 1e-12:
        return "0"
    formatted = f"{value:g}"
    return f"+{formatted}" if value > 0 else formatted


def _fmt_shift(value: float, unit: str) -> str:
    signed = _fmt_signed(value)
    return f"{signed}%" if unit == "%" else f"{signed} pp"


def _fmt_scenario_label(
    capex_pct: float,
    om_pct: float,
    energy_pct: float,
    dr_pp: float,
) -> dict[str, str]:
    zh_parts: list[str] = []
    en_parts: list[str] = []
    if energy_pct != 0.0:
        s = _fmt_shift(energy_pct, "%")
        zh_parts.append(f"能源价格 {s}")
        en_parts.append(f"Energy Price {s}")
    if capex_pct != 0.0:
        s = _fmt_shift(capex_pct, "%")
        zh_parts.append(f"建设造价 {s}")
        en_parts.append(f"CAPEX {s}")
    if om_pct != 0.0:
        s = _fmt_shift(om_pct, "%")
        zh_parts.append(f"运维费用 {s}")
        en_parts.append(f"O&M {s}")
    if dr_pp != 0.0:
        s = _fmt_shift(dr_pp, "pp")
        zh_parts.append(f"折现率 {s}")
        en_parts.append(f"Discount Rate {s}")
    if not zh_parts:
        return {"zh-CN": "基准（0% / 0 pp）", "en-US": "Baseline (0% / 0 pp)"}
    return {"zh-CN": "，".join(zh_parts), "en-US": ", ".join(en_parts)}


def _irr_pct(result: ScenarioEvaluation | None) -> float | None:
    if result is None or result.irr is None:
        return None
    return float(result.irr) * 100.0


def _pct_to_scale(delta_pct: float) -> float:
    if delta_pct == 0.0:
        return 1.0
    return float(Decimal("1") + Decimal(str(delta_pct)) / Decimal("100"))


def _rel_pct_change(
    val_dec: Decimal | None,
    base_dec: Decimal,
    near_zero: float,
) -> float | None:
    """Compute (val - base) / |base| * 100%, returning None when |base| <= near_zero."""
    if val_dec is None:
        return None
    denom = abs(base_dec)
    if float(denom) <= near_zero:
        return None
    return float((val_dec - base_dec) / denom * Decimal("100"))


def _item_key_for_spec(spec: _ItemSpec) -> tuple[str, ...]:
    if spec.kind == "construction":
        base_id = spec.item_id or ""
        if spec.prop:
            return ("construction", spec.instance_id, base_id, spec.prop)
        return ("construction", spec.instance_id, base_id)
    if spec.kind == "maintenance":
        return ("maintenance", spec.instance_id, spec.item_id or "")
    if spec.kind == "energy_tariff":
        return ("energy_tariff", spec.instance_id, spec.interface_id or "")
    return ("max_capacity", spec.instance_id, spec.interface_id or "")


def _classify_monotonicity(
    grid: Sequence[float],
    fmap: Mapping[float, _ScenarioOutcome],
    base_npv_dec: Decimal,
) -> tuple[str, dict[str, Any] | None]:
    valid = [(x, fmap[x].result.npv) for x in grid if fmap[x].result is not None]  # type: ignore[union-attr]
    if len(valid) < 2:
        return "insufficient_points", None
    min_pt = min(valid, key=lambda pair: pair[1])
    max_pt = max(valid, key=lambda pair: pair[1])
    low_d, low_v = valid[0]
    high_d, high_v = valid[-1]
    interior_ext: dict[str, Any] | None = None
    if min_pt[0] not in (low_d, high_d):
        interior_ext = {"kind": "interior_min", "shift": min_pt[0], "npv": float(min_pt[1])}
    elif max_pt[0] not in (low_d, high_d):
        interior_ext = {"kind": "interior_max", "shift": max_pt[0], "npv": float(max_pt[1])}
    low_delta = low_v - base_npv_dec
    high_delta = high_v - base_npv_dec
    if interior_ext is not None:
        return "interior_extremum", interior_ext
    if low_delta < 0 and high_delta < 0:
        return "both_worse", None
    if low_delta > 0 and high_delta > 0:
        return "both_better", None
    return "monotonic", None


def _bisect_root(
    eval_fn: Callable[[float], tuple[float | None, str | None, str | None]],
    lo: float,
    hi: float,
    f_lo: float,
    tol: float,
    max_iter: int = 48,
) -> tuple[float | None, dict[str, Any] | None]:
    if abs(f_lo) <= tol:
        return lo, None
    a, b, fa = lo, hi, f_lo
    for _ in range(max_iter):
        mid = 0.5 * (a + b)
        if abs(b - a) <= tol:
            return mid, None
        f_mid, _irr_st, err = eval_fn(mid)
        if f_mid is None or err is not None:
            return None, {
                "start": min(a, b),
                "end": max(a, b),
                "reason": err or "unevaluable",
            }
        if abs(f_mid) <= tol:
            return mid, None
        if (fa > 0) == (f_mid > 0):
            a, fa = mid, f_mid
        else:
            b = mid
    return 0.5 * (a + b), None


def _golden_extremum(
    eval_fn: Callable[[float], tuple[float | None, str | None, str | None]],
    lo: float,
    hi: float,
    *,
    find_max: bool,
    tol: float,
    max_iter: int = 36,
) -> tuple[tuple[float, float] | None, dict[str, Any] | None]:
    a, b = lo, hi
    c = b - _GOLDEN_RATIO * (b - a)
    d = a + _GOLDEN_RATIO * (b - a)
    fc, _, err_c = eval_fn(c)
    if fc is None or err_c is not None:
        return None, {
            "start": min(a, b),
            "end": max(a, b),
            "reason": err_c or "unevaluable",
        }
    fd, _, err_d = eval_fn(d)
    if fd is None or err_d is not None:
        return None, {
            "start": min(a, b),
            "end": max(a, b),
            "reason": err_d or "unevaluable",
        }
    for _ in range(max_iter):
        if abs(b - a) <= tol:
            break
        better_c = (fc >= fd) if find_max else (fc <= fd)
        if better_c:
            b, d, fd = d, c, fc
            c = b - _GOLDEN_RATIO * (b - a)
            fc, _, err_c = eval_fn(c)
            if fc is None or err_c is not None:
                return None, {
                    "start": min(a, b),
                    "end": max(a, b),
                    "reason": err_c or "unevaluable",
                }
        else:
            a, c, fc = c, d, fd
            d = a + _GOLDEN_RATIO * (b - a)
            fd, _, err_d = eval_fn(d)
            if fd is None or err_d is not None:
                return None, {
                    "start": min(a, b),
                    "end": max(a, b),
                    "reason": err_d or "unevaluable",
                }
    x_opt = 0.5 * (a + b)
    f_opt, _, err_opt = eval_fn(x_opt)
    if f_opt is None or err_opt is not None:
        return None, {
            "start": min(a, b),
            "end": max(a, b),
            "reason": err_opt or "unevaluable",
        }
    return (x_opt, f_opt), None


def _parse_non_negative_number(raw: Any, name: str, default: float = 0.0) -> float:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"parameter {name!r} must be a finite number >= 0")
    val = float(raw)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"parameter {name!r} must be a finite number >= 0")
    return 0.0 if val == 0.0 else val


def solve_breakeven_scan(
    eval_fn: Callable[[float], tuple[float | None, str | None, str | None]],
    *,
    current_quote: float,
    min_value: float,
    max_value: float,
    step: float,
    threshold_value: float = 0.0,
    adverse_direction: str = "increase",
    tolerance: float = 1e-3,
    tangent_tol: float | None = None,
) -> dict[str, Any]:
    """Scan `[min_value, max_value]` at `step` to solve threshold crossings and safety margin.

    Strictly separates:
    - single-point IRR status (`normal` / `no_solution` / `multiple` / `degenerate` /
      `out_of_domain` / `numeric_failure`)
    - 2-orthogonal-field scan result:
      1. `scan_status`: `all_pass` | `all_fail` | `single_crossing` | `multiple_crossings` |
         `tangent_only` | `mixed_no_crossing` | `no_evaluable_points`
      2. `has_unevaluable_intervals`: bool + `unevaluable_intervals`: list
    Never interpolates or root-finds across unevaluable intervals.
    """
    if max_value <= min_value:
        raise ValueError("breakeven max_value must be greater than min_value")
    if step <= 0.0:
        raise ValueError("breakeven step must be positive")
    if adverse_direction not in ("increase", "decrease"):
        raise ValueError(
            f"breakeven adverse_direction must be 'increase' or 'decrease', got {adverse_direction!r}"
        )

    def _shifted_fn(x: float) -> tuple[float | None, str | None, str | None]:
        raw_val, irr_st, err = eval_fn(x)
        if raw_val is None or err is not None:
            return None, irr_st, err
        return raw_val - threshold_value, irr_st, None

    grid: list[float] = []
    cur = min_value
    while cur < max_value - step * 1e-9:
        grid.append(cur)
        cur += step
    grid.append(max_value)

    samples: list[dict[str, Any]] = []
    for x in grid:
        val, irr_st, err = eval_fn(x)
        if val is None or err is not None:
            samples.append(
                {
                    "x": x,
                    "metric": None,
                    "irr_status": irr_st,
                    "passing": None,
                    "error": err or "unevaluable",
                }
            )
        else:
            samples.append(
                {
                    "x": x,
                    "metric": val,
                    "irr_status": irr_st,
                    "passing": (val - threshold_value) >= -tolerance,
                    "error": None,
                }
            )

    evaluable = [s for s in samples if s["metric"] is not None]
    unevaluable_intervals: list[dict[str, Any]] = []
    crossings: list[float] = []
    tangent_points: list[float] = []
    refined_segments: list[tuple[float, float, str]] = []
    refine_tol = min(tolerance, step * 1e-4)
    effective_tangent_tol = tolerance if tangent_tol is None else min(tangent_tol, tolerance)

    def _split_crossing_subseg(
        x_a: float,
        x_b: float,
        f_a: float,
        state_a: str,
        state_b: str,
    ) -> None:
        root, uneval = _bisect_root(_shifted_fn, x_a, x_b, f_a, refine_tol)
        if uneval is not None:
            unevaluable_intervals.append(uneval)
            u_s = max(x_a, float(uneval["start"]))
            u_e = min(x_b, float(uneval["end"]))
            if u_s > x_a:
                refined_segments.append((x_a, u_s, state_a))
            refined_segments.append((u_s, u_e, "unevaluable"))
            if x_b > u_e:
                refined_segments.append((u_e, x_b, state_b))
            return
        if root is not None:
            if not any(abs(c - root) <= tolerance * 2 for c in crossings):
                crossings.append(root)
            if root > x_a:
                refined_segments.append((x_a, root, state_a))
            if x_b > root:
                refined_segments.append((root, x_b, state_b))
            return
        refined_segments.append((x_a, x_b, state_a))

    for idx in range(len(samples) - 1):
        left = samples[idx]
        right = samples[idx + 1]
        xl = float(left["x"])
        xr = float(right["x"])
        if left["metric"] is None or right["metric"] is None:
            unevaluable_intervals.append(
                {
                    "start": xl,
                    "end": xr,
                    "reason": left["error"] or right["error"] or "unevaluable",
                }
            )
            refined_segments.append((xl, xr, "unevaluable"))
            continue

        fl = float(left["metric"]) - threshold_value
        fr = float(right["metric"]) - threshold_value
        state_l = "pass" if bool(left["passing"]) else "fail"
        state_r = "pass" if bool(right["passing"]) else "fail"

        # Exact/near-threshold on left grid point (crossing vs tangency)
        if abs(fl) <= effective_tangent_tol:
            if idx > 0 and samples[idx - 1]["metric"] is not None:
                f_prev = float(samples[idx - 1]["metric"]) - threshold_value
                if abs(f_prev) > effective_tangent_tol and abs(fr) > effective_tangent_tol:
                    if (f_prev > 0) == (fr > 0):
                        if not any(abs(tp - xl) <= tolerance * 2 for tp in tangent_points):
                            tangent_points.append(xl)
                        if f_prev < 0 and fr < 0:
                            refined_segments.append((xl, xl, "pass"))
                    else:
                        if not any(abs(c - xl) <= tolerance * 2 for c in crossings):
                            crossings.append(xl)
            elif abs(fr) > effective_tangent_tol:
                if fr < 0:
                    refined_segments.append((xl, xl, "pass"))
                if not any(abs(c - xl) <= tolerance * 2 for c in crossings):
                    crossings.append(xl)
            refined_segments.append((xl, xr, state_r))
            continue

        # Exact/near-threshold on right grid point (last step or pre-unevaluable)
        if abs(fr) <= effective_tangent_tol:
            refined_segments.append((xl, xr, state_l))
            is_last_edge = idx == len(samples) - 2
            next_uneval = not is_last_edge and samples[idx + 2]["metric"] is None
            if is_last_edge or next_uneval:
                if fl < -effective_tangent_tol:
                    refined_segments.append((xr, xr, "pass"))
                if abs(fl) > effective_tangent_tol and not any(
                    abs(c - xr) <= tolerance * 2 for c in crossings
                ):
                    crossings.append(xr)
            continue

        if (fl > 0) != (fr > 0):
            _split_crossing_subseg(xl, xr, fl, state_l, state_r)
        else:
            # Same sign: golden-section refinement to detect off-grid tangency or interior crossing
            find_max = fl < 0 and fr < 0
            ext, uneval_ext = _golden_extremum(
                _shifted_fn,
                xl,
                xr,
                find_max=find_max,
                tol=refine_tol,
            )
            if uneval_ext is not None:
                unevaluable_intervals.append(uneval_ext)
                u_s = max(xl, float(uneval_ext["start"]))
                u_e = min(xr, float(uneval_ext["end"]))
                if u_s > xl:
                    refined_segments.append((xl, u_s, state_l))
                refined_segments.append((u_s, u_e, "unevaluable"))
                if xr > u_e:
                    refined_segments.append((u_e, xr, state_r))
            elif ext is not None:
                x_ext, f_ext = ext
                if abs(f_ext) <= effective_tangent_tol:
                    if not any(abs(tp - x_ext) <= step * 0.05 for tp in tangent_points):
                        tangent_points.append(x_ext)
                    if fl < 0 and fr < 0:
                        refined_segments.append((xl, x_ext, "fail"))
                        refined_segments.append((x_ext, x_ext, "pass"))
                        refined_segments.append((x_ext, xr, "fail"))
                    else:
                        refined_segments.append((xl, xr, state_l))
                elif (fl < 0 and f_ext > effective_tangent_tol) or (
                    fl > 0 and f_ext < -effective_tangent_tol
                ):
                    state_mid = "pass" if f_ext >= -tolerance else "fail"
                    _split_crossing_subseg(xl, x_ext, fl, state_l, state_mid)
                    _split_crossing_subseg(x_ext, xr, f_ext, state_mid, state_r)
                else:
                    refined_segments.append((xl, xr, state_l))
            else:
                refined_segments.append((xl, xr, state_l))

    crossings.sort()
    tangent_points.sort()

    # Build contiguous passing intervals strictly from the refined partition
    passing_intervals: list[dict[str, Any]] = []
    cur_start: float | None = None
    cur_end: float | None = None
    cur_start_blocked = False
    prev_state: str | None = None
    for seg_start, seg_end, state in refined_segments:
        if state == "pass":
            if cur_start is None:
                cur_start = seg_start
                cur_start_blocked = prev_state == "unevaluable"
            cur_end = seg_end
        else:
            if cur_start is not None and cur_end is not None:
                passing_intervals.append(
                    {
                        "start": cur_start,
                        "end": cur_end,
                        "left_blocked": cur_start_blocked,
                        "right_blocked": state == "unevaluable",
                    }
                )
                cur_start = None
                cur_end = None
        prev_state = state
    if cur_start is not None and cur_end is not None:
        passing_intervals.append(
            {
                "start": cur_start,
                "end": cur_end,
                "left_blocked": cur_start_blocked,
                "right_blocked": False,
            }
        )

    # Determine orthogonal scan_status
    has_uneval = bool(unevaluable_intervals)
    if not evaluable:
        scan_status = "no_evaluable_points"
    elif len(crossings) == 1:
        scan_status = "single_crossing"
    elif len(crossings) >= 2:
        scan_status = "multiple_crossings"
    elif tangent_points:
        scan_status = "tangent_only"
    else:
        any_pass = any(bool(s["passing"]) for s in evaluable)
        any_fail = any(not bool(s["passing"]) for s in evaluable)
        if any_pass and any_fail:
            scan_status = "mixed_no_crossing"
        elif any_pass:
            scan_status = "all_pass"
        else:
            scan_status = "all_fail"

    # Locate current continuous passing interval and adverse-direction safety margin
    current_interval: dict[str, Any] | None = None
    for iv in passing_intervals:
        if iv["start"] - tolerance <= current_quote <= iv["end"] + tolerance:
            current_interval = iv
            break

    adverse_threshold: float | None = None
    safety_margin: float | None = None
    safety_margin_pct: float | None = None
    blocked_by_unevaluable = False
    if current_interval is not None:
        if adverse_direction == "increase":
            if current_interval["right_blocked"]:
                blocked_by_unevaluable = True
            elif current_interval["end"] < max_value - tolerance:
                adverse_threshold = float(current_interval["end"])
                safety_margin = adverse_threshold - current_quote
                if abs(current_quote) > 1e-9:
                    safety_margin_pct = safety_margin / abs(current_quote) * 100.0
        else:
            if current_interval["left_blocked"]:
                blocked_by_unevaluable = True
            elif current_interval["start"] > min_value + tolerance:
                adverse_threshold = float(current_interval["start"])
                safety_margin = current_quote - adverse_threshold
                if abs(current_quote) > 1e-9:
                    safety_margin_pct = safety_margin / abs(current_quote) * 100.0

    min_passing_value: float | None = (
        min(float(iv["start"]) for iv in passing_intervals) if passing_intervals else None
    )
    max_passing_value: float | None = (
        max(float(iv["end"]) for iv in passing_intervals) if passing_intervals else None
    )

    return {
        "scan_status": scan_status,
        "has_unevaluable_intervals": has_uneval,
        "unevaluable_intervals": unevaluable_intervals,
        "current_quote": current_quote,
        "threshold_value": threshold_value,
        "adverse_direction": adverse_direction,
        "crossings": crossings,
        "tangent_points": tangent_points,
        "passing_intervals": passing_intervals,
        "current_passing_interval": current_interval,
        "adverse_threshold": adverse_threshold,
        "current_safety_margin": safety_margin,
        "current_safety_margin_pct": safety_margin_pct,
        "blocked_by_unevaluable": blocked_by_unevaluable,
        "min_passing_value_in_scan": min_passing_value,
        "max_passing_value_in_scan": max_passing_value,
        "max_passing_quote_in_scan": max_passing_value,
        "scan_range": [min_value, max_value],
        "scan_step": step,
        "tolerance": tolerance,
        "samples": samples,
    }


def _load_task_inputs(work_in: Path) -> tuple[list[tuple[Mapping[str, Any], Mapping[str, Any], Path]], bool]:
    tasks_dir = work_in / "tasks"
    if (tasks_dir / "1" / "solution.json").is_file():
        s0 = _read_json(tasks_dir / "0" / "solution.json")
        r0 = _read_json(tasks_dir / "0" / "request.json")
        s1 = _read_json(tasks_dir / "1" / "solution.json")
        r1 = _read_json(tasks_dir / "1" / "request.json")
        return [(s0, r0, tasks_dir / "0"), (s1, r1, tasks_dir / "1")], True
    sol = _read_json(work_in / "solution.json")
    req = _read_json(work_in / "request.json")
    return [(sol, req, work_in)], False


def _assert_feasible(sol: Mapping[str, Any], label: str) -> None:
    if not isinstance(sol, Mapping):
        raise ValueError(f"{label} solution.json must be a JSON object")
    summary = sol.get("solver_summary") or {}
    if not summary.get("has_feasible_solution"):
        raise ValueError(
            f"{PLUGIN_REF} cannot evaluate non-feasible {label} solution "
            f"(math_status={summary.get('math_status')!r})"
        )


def _assert_dual_parity(cand: ForwardFinanceBase, base_task: ForwardFinanceBase) -> None:
    if cand.finance.currency != base_task.finance.currency:
        raise ValueError(
            f"Dual-task sensitivity currency mismatch: "
            f"{cand.finance.currency!r} vs {base_task.finance.currency!r}"
        )
    if (
        cand.evaluation.evaluation_years != base_task.evaluation.evaluation_years
        or cand.evaluation.construction_period != base_task.evaluation.construction_period
        or cand.evaluation.operation_years != base_task.evaluation.operation_years
    ):
        raise ValueError(
            "Dual-task sensitivity evaluation horizon mismatch: "
            f"cand=({cand.evaluation.construction_period}, {cand.evaluation.operation_years}) "
            f"vs base=({base_task.evaluation.construction_period}, "
            f"{base_task.evaluation.operation_years})"
        )
    if cand.base_discount_rate != base_task.base_discount_rate:
        raise ValueError(
            "Dual-task sensitivity requires identical original discount_rate: "
            f"candidate={cand.base_discount_rate} vs baseline={base_task.base_discount_rate}. "
            "Re-solve both tasks under a unified discount rate."
        )


def evaluate(work_in: Path, work_out: Path) -> dict[str, Any]:
    """Run full forward tax-engine sensitivity sweep and emit `evaluation_report.json`."""
    tasks, dual_mode = _load_task_inputs(work_in)
    cand_sol, cand_req, cand_dir = tasks[0]
    _assert_feasible(cand_sol, "candidate")
    params = _load_params(work_in)
    capex_grid: tuple[float, ...] = params["capex_deltas_pct"]
    om_grid: tuple[float, ...] = params["om_deltas_pct"]
    energy_grid: tuple[float, ...] = params["energy_price_deltas_pct"]
    dr_grid: tuple[float, ...] = params["discount_rate_deltas_pp"]
    near_zero: float = params["near_zero_npv_threshold"]
    carrier_grids: dict[str, tuple[float, ...]] = params["carrier_deltas_pct"]
    item_specs: tuple[_ItemSpec, ...] = params["item_perturbations"]
    breakeven_cfg: Mapping[str, Any] | None = params["breakeven"]

    cand_base = ForwardFinanceBase.from_stage_input(cand_sol, cand_req, work_in=cand_dir)
    base_task_base: ForwardFinanceBase | None = None
    if dual_mode:
        b_sol, b_req, b_dir = tasks[1]
        _assert_feasible(b_sol, "baseline")
        base_task_base = ForwardFinanceBase.from_stage_input(b_sol, b_req, work_in=b_dir)
        _assert_dual_parity(cand_base, base_task_base)

    currency = cand_base.finance.currency
    has_static_legacy_baseline = (
        not dual_mode and cand_base.evaluation.comparison.mode == "difference"
    )
    memo: dict[tuple[Any, ...], _ScenarioOutcome] = {}
    infeasible_scenarios: list[dict[str, Any]] = []

    def _run_one(
        *,
        capex_pct: float = 0.0,
        om_pct: float = 0.0,
        energy_pct: float = 0.0,
        dr_pp: float = 0.0,
        carrier_scales: Mapping[str, float] | None = None,
        cand_item_scales: Mapping[tuple[str, ...], float] | None = None,
        base_item_scales: Mapping[tuple[str, ...], float] | None = None,
        annual_subsidy_delta: float = 0.0,
        tou_spread_scale: float = 1.0,
    ) -> ScenarioEvaluation:
        cs = _pct_to_scale(capex_pct)
        os_ = _pct_to_scale(om_pct)
        es = _pct_to_scale(energy_pct)
        if not dual_mode:
            return cand_base.evaluate_scenario(
                capex_scale=cs,
                om_scale=os_,
                energy_price_scale=es,
                discount_rate_delta_pp=dr_pp,
                carrier_scales=carrier_scales,
                item_scales=cand_item_scales,
                bypass_comparison=False,
                annual_subsidy_delta=annual_subsidy_delta,
                tou_spread_scale=tou_spread_scale,
            )
        assert base_task_base is not None
        # Dual-task mode: ALWAYS bypass legacy difference subtraction on both tasks
        c_res = cand_base.evaluate_scenario(
            capex_scale=cs,
            om_scale=os_,
            energy_price_scale=es,
            discount_rate_delta_pp=dr_pp,
            carrier_scales=carrier_scales,
            item_scales=cand_item_scales,
            bypass_comparison=True,
            annual_subsidy_delta=annual_subsidy_delta,
            tou_spread_scale=tou_spread_scale,
        )
        b_res = base_task_base.evaluate_scenario(
            capex_scale=cs,
            om_scale=os_,
            energy_price_scale=es,
            discount_rate_delta_pp=dr_pp,
            carrier_scales=carrier_scales,
            item_scales=base_item_scales,
            bypass_comparison=True,
            tou_spread_scale=tou_spread_scale,
        )
        return evaluate_flows_incremental(
            c_res.eval_flows,
            b_res.eval_flows,
            c_res.discount_rate,
            cand_base.evaluation.evaluation_years,
            currency=currency,
            price_basis=cand_base.finance.price_basis,
            base_year=cand_base.finance.base_year,
            construction_total=c_res.construction_total - b_res.construction_total,
        )

    # Baseline 0% / 0 pp MUST succeed (exact parity with finance@1.4.0 / incremental_finance@1.0.0)
    base_res = _run_one()
    memo[("macro", 0.0, 0.0, 0.0, 0.0)] = _ScenarioOutcome(result=base_res, error=None)

    def eval_point(
        capex_pct: float = 0.0,
        om_pct: float = 0.0,
        energy_pct: float = 0.0,
        dr_pp: float = 0.0,
    ) -> _ScenarioOutcome:
        key = ("macro", capex_pct, om_pct, energy_pct, dr_pp)
        cached = memo.get(key)
        if cached is not None:
            return cached
        try:
            if capex_pct == 0.0 and om_pct == 0.0 and energy_pct == 0.0 and dr_pp != 0.0:
                res = cand_base.evaluate_discount_only(base_res, discount_rate_delta_pp=dr_pp)
            else:
                res = _run_one(
                    capex_pct=capex_pct,
                    om_pct=om_pct,
                    energy_pct=energy_pct,
                    dr_pp=dr_pp,
                )
            outcome = _ScenarioOutcome(result=res, error=None)
        except ValueError as exc:
            err_msg = str(exc)
            outcome = _ScenarioOutcome(result=None, error=err_msg)
            infeasible_scenarios.append(
                {
                    "scenario": _fmt_scenario_label(capex_pct, om_pct, energy_pct, dr_pp),
                    "capex_delta_pct": capex_pct,
                    "om_delta_pct": om_pct,
                    "energy_price_delta_pct": energy_pct,
                    "discount_rate_delta_pp": dr_pp,
                    "reason": err_msg,
                }
            )
        memo[key] = outcome
        return outcome

    base_npv_dec = base_res.npv
    base_npv = float(base_npv_dec)
    base_irr_pct = _irr_pct(base_res)

    # 1D macro sweeps
    one_d_results: dict[str, dict[float, _ScenarioOutcome]] = {
        "energy_price": {d: eval_point(energy_pct=d) for d in energy_grid},
        "capex": {d: eval_point(capex_pct=d) for d in capex_grid},
        "om": {d: eval_point(om_pct=d) for d in om_grid},
        "discount_rate": {d: eval_point(dr_pp=d) for d in dr_grid},
    }
    grids_by_factor: dict[str, tuple[float, ...]] = {
        "energy_price": energy_grid,
        "capex": capex_grid,
        "om": om_grid,
        "discount_rate": dr_grid,
    }

    # Optional carrier-level uniform perturbations
    carrier_results: dict[str, dict[float, _ScenarioOutcome]] = {}
    for cname, cgrid in carrier_grids.items():
        cmap: dict[float, _ScenarioOutcome] = {}
        for d in cgrid:
            try:
                res = _run_one(carrier_scales={cname: _pct_to_scale(d)})
                cmap[d] = _ScenarioOutcome(result=res, error=None)
            except ValueError as exc:
                cmap[d] = _ScenarioOutcome(result=None, error=str(exc))
        carrier_results[cname] = cmap

    # Optional fine-grained item perturbations
    item_results: list[tuple[_ItemSpec, dict[float, _ScenarioOutcome]]] = []
    for spec in item_specs:
        imap: dict[float, _ScenarioOutcome] = {}
        ikey = _item_key_for_spec(spec)
        for d in spec.deltas_pct:
            s_val = _pct_to_scale(d)
            c_map = {ikey: s_val} if spec.slot == "candidate" else None
            b_map = {ikey: s_val} if spec.slot == "baseline" else None
            try:
                res = _run_one(cand_item_scales=c_map, base_item_scales=b_map)
                imap[d] = _ScenarioOutcome(result=res, error=None)
            except ValueError as exc:
                imap[d] = _ScenarioOutcome(result=None, error=str(exc))
        item_results.append((spec, imap))

    # 2D matrix: Energy Price (rows) x CAPEX (columns)
    matrix_results: dict[tuple[float, float], _ScenarioOutcome] = {
        (ep, cx): eval_point(capex_pct=cx, energy_pct=ep)
        for ep in energy_grid
        for cx in capex_grid
    }

    # Compute 1D tornado statistics (true bidirectional: NO 3rd max_npv_swing bar)
    factor_stats: dict[str, dict[str, Any]] = {}
    ranked_entries: list[dict[str, Any]] = []
    for order_idx, (fkey, flabel, axis_label, funit) in enumerate(_FACTOR_META):
        grid = grids_by_factor[fkey]
        fmap = one_d_results[fkey]
        low_d, high_d = grid[0], grid[-1]
        low_res = fmap[low_d].result
        high_res = fmap[high_d].result
        low_npv_dec = None if low_res is None else low_res.npv
        high_npv_dec = None if high_res is None else high_res.npv
        valid_npv_decs = [fmap[d].result.npv for d in grid if fmap[d].result is not None]  # type: ignore[union-attr]
        if len(valid_npv_decs) >= 2:
            swing_dec = max(valid_npv_decs) - min(valid_npv_decs)
            swing: float | None = float(swing_dec)
            swing_pct = (
                None
                if float(abs(base_npv_dec)) <= near_zero
                else round(float(swing_dec / abs(base_npv_dec) * Decimal("100")), 4)
            )
        else:
            swing = None
            swing_pct = None
        mono_status, interior_ext = _classify_monotonicity(grid, fmap, base_npv_dec)
        entry = {
            "key": fkey,
            "order_idx": order_idx,
            "label": flabel,
            "axis_label": axis_label,
            "unit": funit,
            "low_shift": _fmt_shift(low_d, funit),
            "high_shift": _fmt_shift(high_d, funit),
            "low_npv": None if low_npv_dec is None else float(low_npv_dec),
            "high_npv": None if high_npv_dec is None else float(high_npv_dec),
            "npv_swing": swing,
            "npv_swing_pct": swing_pct,
            "low_delta_npv": None if low_npv_dec is None else float(low_npv_dec - base_npv_dec),
            "high_delta_npv": None if high_npv_dec is None else float(high_npv_dec - base_npv_dec),
            "low_irr_pct": _irr_pct(low_res),
            "high_irr_pct": _irr_pct(high_res),
            "monotonicity": mono_status,
            "interior_extremum": interior_ext,
        }
        factor_stats[fkey] = entry
        ranked_entries.append(entry)

    ranked_entries.sort(
        key=lambda item: (
            0 if item["npv_swing"] is not None else 1,
            -(item["npv_swing"] if item["npv_swing"] is not None else 0.0),
            item["order_idx"],
        )
    )
    top_driver = ranked_entries[0]

    # Chart 1: True bidirectional Tornado chart (NO 3rd max_npv_swing bar)
    tornado_chart = {
        "id": "npv_tornado_swing",
        "title": {
            "zh-CN": (
                "单因素增量税后 ΔNPV 双向龙卷风图（固定装机、原调度）"
                if dual_mode
                else "单因素税后 ΔNPV 双向龙卷风图（固定装机、原调度）"
            ),
            "en-US": (
                "1D Incremental ΔNPV Bidirectional Tornado (Fixed Sizing & Dispatch)"
                if dual_mode
                else "1D After-Tax ΔNPV Bidirectional Tornado (Fixed Sizing & Dispatch)"
            ),
        },
        "x_label": {
            "zh-CN": "敏感性因素（按全扫描区间极差降序）",
            "en-US": "Sensitivity Factor (Ranked by Full-Scan Range)",
        },
        "y_label": {
            "zh-CN": "相对基准 ΔNPV",
            "en-US": "ΔNPV vs. Baseline",
        },
        "y_unit": currency,
        "chart_type": "tornado",
        "x_values": [item["axis_label"] for item in ranked_entries],
        "reference_lines": [
            {
                "axis": "y",
                "value": 0,
                "label": {"zh-CN": "基准零线", "en-US": "Baseline (0)"},
                "style": "dashed",
            }
        ],
        "series": [
            {
                "id": "low_perturbation_delta_npv",
                "label": {"zh-CN": "下限扰动档 ΔNPV", "en-US": "Low-Shift ΔNPV"},
                "unit": currency,
                "values": [item["low_delta_npv"] for item in ranked_entries],
            },
            {
                "id": "high_perturbation_delta_npv",
                "label": {"zh-CN": "上限扰动档 ΔNPV", "en-US": "High-Shift ΔNPV"},
                "unit": currency,
                "values": [item["high_delta_npv"] for item in ranked_entries],
            },
        ],
    }

    # Helpers for 3-basis spider charts (strict % vs pp scale isolation)
    def _out_npv(m: Mapping[float, _ScenarioOutcome], k: float) -> float | None:
        o = m.get(k)
        return None if (o is None or o.result is None) else float(o.result.npv)

    def _out_delta(m: Mapping[float, _ScenarioOutcome], k: float) -> float | None:
        o = m.get(k)
        return None if (o is None or o.result is None) else float(o.result.npv - base_npv_dec)

    def _out_pct(m: Mapping[float, _ScenarioOutcome], k: float) -> float | None:
        o = m.get(k)
        if o is None or o.result is None:
            return None
        return _rel_pct_change(o.result.npv, base_npv_dec, near_zero)

    union_pct_grid = sorted(set(energy_grid) | set(capex_grid) | set(om_grid))
    pct_charts = [
        {
            "id": "npv_1d_curves",
            "title": {
                "zh-CN": "单因素扰动下的税后 NPV 曲线（% 尺度）",
                "en-US": "1D After-Tax NPV Curves (% Scale)",
            },
            "x_label": {"zh-CN": "相对基准扰动幅度", "en-US": "Perturbation vs. Baseline"},
            "x_unit": "%",
            "y_label": {"zh-CN": "税后净现值（NPV）", "en-US": "After-Tax NPV"},
            "y_unit": currency,
            "chart_type": "line",
            "x_values": union_pct_grid,
            "reference_lines": [
                {"axis": "y", "value": 0, "style": "dashed"},
                {"axis": "x", "value": 0, "style": "dotted"},
            ],
            "series": [
                {
                    "id": "energy_price_npv",
                    "label": {"zh-CN": "能源价格（含需量费）", "en-US": "Energy Price"},
                    "unit": currency,
                    "values": [_out_npv(one_d_results["energy_price"], x) for x in union_pct_grid],
                },
                {
                    "id": "capex_npv",
                    "label": {"zh-CN": "建设造价（CAPEX）", "en-US": "CAPEX"},
                    "unit": currency,
                    "values": [_out_npv(one_d_results["capex"], x) for x in union_pct_grid],
                },
                {
                    "id": "om_npv",
                    "label": {"zh-CN": "运维费用（O&M）", "en-US": "O&M"},
                    "unit": currency,
                    "values": [_out_npv(one_d_results["om"], x) for x in union_pct_grid],
                },
            ],
        },
        {
            "id": "delta_npv_1d_curves",
            "title": {
                "zh-CN": "单因素扰动下的税后 ΔNPV 曲线（% 尺度）",
                "en-US": "1D After-Tax ΔNPV Spider Curves (% Scale)",
            },
            "x_label": {"zh-CN": "相对基准扰动幅度", "en-US": "Perturbation vs. Baseline"},
            "x_unit": "%",
            "y_label": {"zh-CN": "相对基准 ΔNPV", "en-US": "ΔNPV vs. Baseline"},
            "y_unit": currency,
            "chart_type": "line",
            "x_values": union_pct_grid,
            "reference_lines": [
                {"axis": "y", "value": 0, "style": "dashed"},
                {"axis": "x", "value": 0, "style": "dotted"},
            ],
            "series": [
                {
                    "id": "energy_price_delta_npv",
                    "label": {"zh-CN": "能源价格（含需量费）", "en-US": "Energy Price"},
                    "unit": currency,
                    "values": [_out_delta(one_d_results["energy_price"], x) for x in union_pct_grid],
                },
                {
                    "id": "capex_delta_npv",
                    "label": {"zh-CN": "建设造价（CAPEX）", "en-US": "CAPEX"},
                    "unit": currency,
                    "values": [_out_delta(one_d_results["capex"], x) for x in union_pct_grid],
                },
                {
                    "id": "om_delta_npv",
                    "label": {"zh-CN": "运维费用（O&M）", "en-US": "O&M"},
                    "unit": currency,
                    "values": [_out_delta(one_d_results["om"], x) for x in union_pct_grid],
                },
            ],
        },
        {
            "id": "pct_change_1d_curves",
            "title": {
                "zh-CN": "单因素扰动下的相对变化率蜘蛛图（% 尺度，分母 |NPV_base|）",
                "en-US": "1D Relative % Change Spider Curves (% Scale, |NPV_base| denom)",
            },
            "x_label": {"zh-CN": "相对基准扰动幅度", "en-US": "Perturbation vs. Baseline"},
            "x_unit": "%",
            "y_label": {"zh-CN": "相对变化率", "en-US": "Relative Change"},
            "y_unit": "%",
            "chart_type": "line",
            "x_values": union_pct_grid,
            "reference_lines": [
                {"axis": "y", "value": 0, "style": "dashed"},
                {"axis": "x", "value": 0, "style": "dotted"},
            ],
            "series": [
                {
                    "id": "energy_price_pct",
                    "label": {"zh-CN": "能源价格（含需量费）", "en-US": "Energy Price"},
                    "unit": "%",
                    "values": [_out_pct(one_d_results["energy_price"], x) for x in union_pct_grid],
                },
                {
                    "id": "capex_pct",
                    "label": {"zh-CN": "建设造价（CAPEX）", "en-US": "CAPEX"},
                    "unit": "%",
                    "values": [_out_pct(one_d_results["capex"], x) for x in union_pct_grid],
                },
                {
                    "id": "om_pct",
                    "label": {"zh-CN": "运维费用（O&M）", "en-US": "O&M"},
                    "unit": "%",
                    "values": [_out_pct(one_d_results["om"], x) for x in union_pct_grid],
                },
            ],
        },
    ]

    # Strictly isolated pp-scale discount rate charts
    pp_charts = [
        {
            "id": "npv_discount_rate_curve",
            "title": {
                "zh-CN": "折现率扰动下的税后 NPV 曲线（pp 尺度）",
                "en-US": "After-Tax NPV vs. Discount Rate Shift (pp Scale)",
            },
            "x_label": {"zh-CN": "折现率偏移", "en-US": "Discount Rate Shift"},
            "x_unit": "pp",
            "y_label": {"zh-CN": "税后净现值（NPV）", "en-US": "After-Tax NPV"},
            "y_unit": currency,
            "chart_type": "line",
            "x_values": list(dr_grid),
            "reference_lines": [
                {"axis": "y", "value": 0, "style": "dashed"},
                {"axis": "x", "value": 0, "style": "dotted"},
            ],
            "series": [
                {
                    "id": "discount_rate_npv",
                    "label": {"zh-CN": "折现率", "en-US": "Discount Rate"},
                    "unit": currency,
                    "values": [_out_npv(one_d_results["discount_rate"], d) for d in dr_grid],
                }
            ],
        },
        {
            "id": "delta_npv_discount_rate_curve",
            "title": {
                "zh-CN": "折现率扰动下的税后 ΔNPV 曲线（pp 尺度）",
                "en-US": "After-Tax ΔNPV vs. Discount Rate Shift (pp Scale)",
            },
            "x_label": {"zh-CN": "折现率偏移", "en-US": "Discount Rate Shift"},
            "x_unit": "pp",
            "y_label": {"zh-CN": "相对基准 ΔNPV", "en-US": "ΔNPV vs. Baseline"},
            "y_unit": currency,
            "chart_type": "line",
            "x_values": list(dr_grid),
            "reference_lines": [
                {"axis": "y", "value": 0, "style": "dashed"},
                {"axis": "x", "value": 0, "style": "dotted"},
            ],
            "series": [
                {
                    "id": "discount_rate_delta_npv",
                    "label": {"zh-CN": "折现率", "en-US": "Discount Rate"},
                    "unit": currency,
                    "values": [_out_delta(one_d_results["discount_rate"], d) for d in dr_grid],
                }
            ],
        },
        {
            "id": "pct_change_discount_rate_curve",
            "title": {
                "zh-CN": "折现率扰动下的相对变化率（pp 尺度）",
                "en-US": "Relative % Change vs. Discount Rate Shift (pp Scale)",
            },
            "x_label": {"zh-CN": "折现率偏移", "en-US": "Discount Rate Shift"},
            "x_unit": "pp",
            "y_label": {"zh-CN": "相对变化率", "en-US": "Relative Change"},
            "y_unit": "%",
            "chart_type": "line",
            "x_values": list(dr_grid),
            "reference_lines": [
                {"axis": "y", "value": 0, "style": "dashed"},
                {"axis": "x", "value": 0, "style": "dotted"},
            ],
            "series": [
                {
                    "id": "discount_rate_pct",
                    "label": {"zh-CN": "折现率", "en-US": "Discount Rate"},
                    "unit": "%",
                    "values": [_out_pct(one_d_results["discount_rate"], d) for d in dr_grid],
                }
            ],
        },
    ]

    global_target_irr_pct = _parse_non_negative_number(
        breakeven_cfg.get("target_irr_pct") if breakeven_cfg is not None else None,
        "breakeven.target_irr_pct",
        default=float(params["target_irr_pct"]),
    )

    # 2D Heatmaps: Energy Price (%) x CAPEX (%) for BOTH NPV and IRR
    heatmap_chart = {
        "id": "heatmap_energy_price_x_capex_npv",
        "title": {
            "zh-CN": "能源价格（%）× 建设造价（%）税后 NPV 热力图",
            "en-US": "2D After-Tax NPV Heatmap: Energy Price (%) × CAPEX (%)",
        },
        "x_label": {"zh-CN": "建设造价扰动", "en-US": "CAPEX Shift"},
        "x_unit": "%",
        "y_label": {"zh-CN": "能源价格扰动", "en-US": "Energy Price Shift"},
        "y_unit": currency,
        "chart_type": "heatmap",
        "x_values": [_fmt_shift(cx, "%") for cx in capex_grid],
        "y_values": [_fmt_shift(ep, "%") for ep in energy_grid],
        "baseline_point": {
            "x": _fmt_shift(0.0, "%"),
            "y": _fmt_shift(0.0, "%"),
            "label": {"zh-CN": "基准点", "en-US": "Baseline"},
        },
        "series": [
            {
                "id": f"ep_{idx}",
                "label": _fmt_shift(ep, "%"),
                "unit": currency,
                "values": [
                    None
                    if matrix_results[(ep, cx)].result is None
                    else float(matrix_results[(ep, cx)].result.npv)  # type: ignore[union-attr]
                    for cx in capex_grid
                ],
            }
            for idx, ep in enumerate(energy_grid)
        ],
    }

    irr_heatmap_chart = {
        "id": "heatmap_energy_price_x_capex_irr",
        "title": {
            "zh-CN": (
                f"能源价格（%）× 建设造价（%）税后 IRR 热力图（达标门槛：{global_target_irr_pct:g}%）"
            ),
            "en-US": (
                f"2D After-Tax IRR Heatmap: Energy Price (%) × CAPEX (%) "
                f"(Pass Threshold: {global_target_irr_pct:g}%)"
            ),
        },
        "x_label": {"zh-CN": "建设造价扰动", "en-US": "CAPEX Shift"},
        "x_unit": "%",
        "y_label": {"zh-CN": "能源价格扰动", "en-US": "Energy Price Shift"},
        "y_unit": "%",
        "chart_type": "heatmap",
        "x_values": [_fmt_shift(cx, "%") for cx in capex_grid],
        "y_values": [_fmt_shift(ep, "%") for ep in energy_grid],
        "baseline_point": {
            "x": _fmt_shift(0.0, "%"),
            "y": _fmt_shift(0.0, "%"),
            "label": {"zh-CN": "基准点", "en-US": "Baseline"},
        },
        "series": [
            {
                "id": f"ep_irr_{idx}",
                "label": _fmt_shift(ep, "%"),
                "unit": "%",
                "values": [
                    _irr_pct(matrix_results[(ep, cx)].result)
                    for cx in capex_grid
                ],
            }
            for idx, ep in enumerate(energy_grid)
        ],
    }

    charts: list[dict[str, Any]] = [
        tornado_chart,
        *pct_charts,
        *pp_charts,
        heatmap_chart,
        irr_heatmap_chart,
    ]

    # Optional breakeven analysis
    breakeven_outputs: list[dict[str, Any]] = []
    if breakeven_cfg is not None:
        target_mode = str(breakeven_cfg.get("target_mode") or "npv_zero")
        for idx, t_cfg in enumerate(breakeven_cfg.get("targets") or ()):
            kind = str(t_cfg["kind"])
            slot = str(t_cfg.get("slot") or "candidate")
            label = str(t_cfg.get("label") or f"{kind}_{idx}")
            tol = float(t_cfg.get("tolerance") or 1e-3)
            target_irr_pct = _parse_non_negative_number(
                t_cfg.get("target_irr_pct"),
                f"breakeven.targets[{idx}].target_irr_pct",
                default=global_target_irr_pct,
            )
            threshold_value = target_irr_pct if target_mode == "irr_non_negative" else 0.0
            default_adverse = "decrease" if kind in ("subsidy", "peak_valley_spread") else "increase"
            adverse_direction = str(t_cfg.get("adverse_direction") or default_adverse)
            baseline_spread_cny_kwh: float | None = None
            if kind == "total_price":
                base_cap = float(base_res.construction_total)
                cur_val = float(t_cfg.get("current_value", base_cap))
                min_v = float(t_cfg.get("min_value", 0.0))
                max_v = float(t_cfg.get("max_value", max(cur_val * 2.5, 1.0)))
                step_v = float(t_cfg.get("step", max((max_v - min_v) / 20.0, 1e-3)))

                def _eval_total_price(
                    x: float,
                    _cur: float = cur_val,
                    _mode: str = target_mode,
                ) -> tuple[float | None, str | None, str | None]:
                    if abs(_cur) <= 1e-9:
                        return None, None, "zero_base_capex"
                    pct = (x / _cur - 1.0) * 100.0
                    try:
                        r = _run_one(capex_pct=pct)
                    except ValueError as exc:
                        return None, None, str(exc)
                    metric = (r.irr * 100.0 if r.irr is not None else None) if _mode == "irr_non_negative" else float(r.npv)
                    return metric, r.irr_status, None

                res_be = solve_breakeven_scan(
                    _eval_total_price,
                    current_quote=cur_val,
                    min_value=min_v,
                    max_value=max_v,
                    step=step_v,
                    threshold_value=threshold_value,
                    adverse_direction=adverse_direction,
                    tolerance=tol,
                )
            elif kind == "subsidy":
                cur_val = float(t_cfg.get("current_value", 0.0))
                min_v = float(t_cfg.get("min_value", 0.0))
                max_v = float(t_cfg.get("max_value", max(abs(base_npv) * 0.5, 1.0)))
                step_v = float(t_cfg.get("step", max((max_v - min_v) / 20.0, 1e-3)))

                def _eval_subsidy(
                    x: float,
                    _mode: str = target_mode,
                ) -> tuple[float | None, str | None, str | None]:
                    try:
                        r = _run_one(annual_subsidy_delta=x)
                    except ValueError as exc:
                        return None, None, str(exc)
                    metric = (r.irr * 100.0 if r.irr is not None else None) if _mode == "irr_non_negative" else float(r.npv)
                    return metric, r.irr_status, None

                res_be = solve_breakeven_scan(
                    _eval_subsidy,
                    current_quote=cur_val,
                    min_value=min_v,
                    max_value=max_v,
                    step=step_v,
                    threshold_value=threshold_value,
                    adverse_direction=adverse_direction,
                    tolerance=tol,
                )
            elif kind == "unit_price":
                inst = str(t_cfg.get("instance_id") or "")
                item_id = str(t_cfg.get("item_id") or "")
                prop = str(t_cfg.get("property") or "")
                ikey: tuple[str, ...] = (
                    ("construction", inst, item_id, prop)
                    if prop
                    else ("construction", inst, item_id)
                )
                cur_val = float(t_cfg.get("current_value", 1.0))
                min_v = float(t_cfg.get("min_value", 0.0))
                max_v = float(t_cfg.get("max_value", max(cur_val * 2.5, 1.0)))
                step_v = float(t_cfg.get("step", max((max_v - min_v) / 20.0, 1e-3)))

                def _eval_unit_price(
                    x: float,
                    _cur: float = cur_val,
                    _ikey: tuple[str, ...] = ikey,
                    _slot: str = slot,
                    _mode: str = target_mode,
                ) -> tuple[float | None, str | None, str | None]:
                    if abs(_cur) <= 1e-9:
                        return None, None, "zero_base_unit_price"
                    scale = x / _cur
                    cm = {_ikey: scale} if _slot == "candidate" else None
                    bm = {_ikey: scale} if _slot == "baseline" else None
                    try:
                        r = _run_one(cand_item_scales=cm, base_item_scales=bm)
                    except ValueError as exc:
                        return None, None, str(exc)
                    metric = (r.irr * 100.0 if r.irr is not None else None) if _mode == "irr_non_negative" else float(r.npv)
                    return metric, r.irr_status, None

                res_be = solve_breakeven_scan(
                    _eval_unit_price,
                    current_quote=cur_val,
                    min_value=min_v,
                    max_value=max_v,
                    step=step_v,
                    threshold_value=threshold_value,
                    adverse_direction=adverse_direction,
                    tolerance=tol,
                )
            else:
                baseline_spread_cny_kwh = cand_base.baseline_peak_valley_spread_cny_per_kwh()
                if baseline_spread_cny_kwh is not None and baseline_spread_cny_kwh > 0.0:
                    cur_val = float(baseline_spread_cny_kwh)
                else:
                    cur_val = float(t_cfg.get("current_value", 0.0))
                min_v = float(t_cfg.get("min_value", 0.0))
                max_v = float(t_cfg.get("max_value", max(cur_val * 2.5, 1.0)))
                step_v = float(t_cfg.get("step", max((max_v - min_v) / 20.0, 1e-3)))

                def _eval_spread(
                    x: float,
                    _base_spread: float | None = baseline_spread_cny_kwh,
                    _mode: str = target_mode,
                ) -> tuple[float | None, str | None, str | None]:
                    if _base_spread is None or _base_spread <= 1e-12:
                        return None, None, "no_tou_tariff_spread"
                    spread_scale = x / _base_spread
                    try:
                        r = _run_one(tou_spread_scale=spread_scale)
                    except ValueError as exc:
                        return None, None, str(exc)
                    metric = (r.irr * 100.0 if r.irr is not None else None) if _mode == "irr_non_negative" else float(r.npv)
                    return metric, r.irr_status, None

                res_be = solve_breakeven_scan(
                    _eval_spread,
                    current_quote=cur_val,
                    min_value=min_v,
                    max_value=max_v,
                    step=step_v,
                    threshold_value=threshold_value,
                    adverse_direction=adverse_direction,
                    tolerance=tol,
                )

            res_be["kind"] = kind
            res_be["label"] = label
            res_be["target_mode"] = target_mode
            res_be["target_irr_pct"] = target_irr_pct
            if kind == "peak_valley_spread":
                res_be["baseline_peak_valley_spread_cny_per_kwh"] = baseline_spread_cny_kwh
                res_be["min_effective_peak_valley_spread_cny_per_kwh"] = res_be[
                    "adverse_threshold"
                ]
            breakeven_outputs.append(res_be)

            ref_label = (
                {
                    "zh-CN": f"目标 IRR ({target_irr_pct:g}%)",
                    "en-US": f"Target IRR ({target_irr_pct:g}%)",
                }
                if target_mode == "irr_non_negative"
                else {"zh-CN": "门槛线", "en-US": "Threshold (0)"}
            )
            charts.append(
                {
                    "id": f"breakeven_{idx}",
                    "title": {
                        "zh-CN": f"临界值交点图：{label}",
                        "en-US": f"Breakeven Crossing Curve: {label}",
                    },
                    "x_label": {"zh-CN": label, "en-US": label},
                    "y_label": {
                        "zh-CN": "IRR (%)" if target_mode == "irr_non_negative" else "NPV",
                        "en-US": "IRR (%)" if target_mode == "irr_non_negative" else "NPV",
                    },
                    "y_unit": "%" if target_mode == "irr_non_negative" else currency,
                    "chart_type": "line",
                    "x_values": [s["x"] for s in res_be["samples"]],
                    "reference_lines": [
                        {
                            "axis": "y",
                            "value": threshold_value,
                            "label": ref_label,
                            "style": "dashed",
                        },
                        {
                            "axis": "x",
                            "value": cur_val,
                            "label": {"zh-CN": "当前报价", "en-US": "Current Quote"},
                            "style": "dotted",
                        },
                    ],
                    "series": [
                        {
                            "id": f"be_metric_{idx}",
                            "label": label,
                            "unit": "%" if target_mode == "irr_non_negative" else currency,
                            "values": [s["metric"] for s in res_be["samples"]],
                        }
                    ],
                }
            )

    # Tables
    tornado_table = {
        "id": "tornado_summary",
        "title": {
            "zh-CN": "单因素财务敏感性排序表（固定装机、原调度）",
            "en-US": "1D Financial Sensitivity Summary (Fixed Sizing & Baseline Dispatch)",
        },
        "columns": [
            {"id": "factor", "label": {"zh-CN": "敏感性因素", "en-US": "Factor"}},
            {"id": "low_shift", "label": {"zh-CN": "下限扰动", "en-US": "Low Shift"}},
            {"id": "high_shift", "label": {"zh-CN": "上限扰动", "en-US": "High Shift"}},
            {"id": "low_npv", "label": {"zh-CN": "下限税后 NPV", "en-US": "Low NPV"}, "unit": currency},
            {"id": "base_npv", "label": {"zh-CN": "基准税后 NPV", "en-US": "Base NPV"}, "unit": currency},
            {"id": "high_npv", "label": {"zh-CN": "上限税后 NPV", "en-US": "High NPV"}, "unit": currency},
            {"id": "npv_swing", "label": {"zh-CN": "全区间极差", "en-US": "Full-Scan Range"}, "unit": currency},
            {"id": "npv_swing_pct", "label": {"zh-CN": "相对摆幅", "en-US": "Swing vs. |Base|"}, "unit": "%"},
            {"id": "monotonicity", "label": {"zh-CN": "单调性", "en-US": "Monotonicity"}},
            {"id": "low_irr_pct", "label": {"zh-CN": "下限 IRR", "en-US": "Low IRR"}, "unit": "%"},
            {"id": "base_irr_pct", "label": {"zh-CN": "基准 IRR", "en-US": "Base IRR"}, "unit": "%"},
            {"id": "high_irr_pct", "label": {"zh-CN": "上限 IRR", "en-US": "High IRR"}, "unit": "%"},
        ],
        "rows": [
            [
                item["label"],
                item["low_shift"],
                item["high_shift"],
                item["low_npv"],
                base_npv,
                item["high_npv"],
                item["npv_swing"],
                item["npv_swing_pct"],
                item["monotonicity"],
                item["low_irr_pct"],
                base_irr_pct,
                item["high_irr_pct"],
            ]
            for item in ranked_entries
        ],
    }

    npv_matrix_columns = [
        {
            "id": "energy_price_delta_pct",
            "label": {"zh-CN": "能源价格 \\ 建设造价", "en-US": "Energy Price \\ CAPEX"},
            "unit": "%",
        }
    ]
    irr_matrix_columns = [
        {
            "id": "energy_price_delta_pct",
            "label": {"zh-CN": "能源价格 \\ 建设造价", "en-US": "Energy Price \\ CAPEX"},
            "unit": "%",
        }
    ]
    for idx, cx in enumerate(capex_grid):
        shift_str = _fmt_shift(cx, "%")
        npv_matrix_columns.append(
            {
                "id": f"capex_{idx}",
                "label": {"zh-CN": f"造价 {shift_str}", "en-US": f"CAPEX {shift_str}"},
                "unit": currency,
            }
        )
        irr_matrix_columns.append(
            {
                "id": f"capex_{idx}",
                "label": {"zh-CN": f"造价 {shift_str}", "en-US": f"CAPEX {shift_str}"},
                "unit": "%",
            }
        )

    npv_matrix_table = {
        "id": "matrix_energy_price_x_capex_npv",
        "title": {
            "zh-CN": "能源价格 × 建设造价 二维税后 NPV 矩阵",
            "en-US": "2D After-Tax NPV Matrix: Energy Price × CAPEX",
        },
        "columns": npv_matrix_columns,
        "rows": [
            [_fmt_shift(ep, "%")]
            + [
                None
                if matrix_results[(ep, cx)].result is None
                else float(matrix_results[(ep, cx)].result.npv)  # type: ignore[union-attr]
                for cx in capex_grid
            ]
            for ep in energy_grid
        ],
    }
    irr_matrix_table = {
        "id": "matrix_energy_price_x_capex_irr",
        "title": {
            "zh-CN": "能源价格 × 建设造价 二维税后 IRR 矩阵",
            "en-US": "2D After-Tax IRR Matrix: Energy Price × CAPEX",
        },
        "columns": irr_matrix_columns,
        "rows": [
            [_fmt_shift(ep, "%")]
            + [_irr_pct(matrix_results[(ep, cx)].result) for cx in capex_grid]
            for ep in energy_grid
        ],
    }

    tables: list[dict[str, Any]] = [tornado_table, npv_matrix_table, irr_matrix_table]
    if carrier_results:
        tables.append(
            {
                "id": "carrier_sensitivity_summary",
                "title": {
                    "zh-CN": "按能源载体统一调价敏感性明细",
                    "en-US": "Per-Carrier Uniform Tariff Sensitivity",
                },
                "columns": [
                    {"id": "carrier", "label": {"zh-CN": "载体", "en-US": "Carrier"}},
                    {"id": "shift_pct", "label": {"zh-CN": "扰动", "en-US": "Shift"}, "unit": "%"},
                    {"id": "npv", "label": {"zh-CN": "税后 NPV", "en-US": "NPV"}, "unit": currency},
                    {"id": "delta_npv", "label": {"zh-CN": "ΔNPV", "en-US": "ΔNPV"}, "unit": currency},
                    {"id": "pct_change", "label": {"zh-CN": "相对变化率", "en-US": "Rel %"}, "unit": "%"},
                ],
                "rows": [
                    [
                        cname,
                        d,
                        _out_npv(cmap, d),
                        _out_delta(cmap, d),
                        _out_pct(cmap, d),
                    ]
                    for cname, cmap in carrier_results.items()
                    for d in sorted(cmap)
                ],
            }
        )
    if item_results:
        tables.append(
            {
                "id": "item_sensitivity_summary",
                "title": {
                    "zh-CN": "细粒度分项点选扰动明细",
                    "en-US": "Fine-Grained Item Perturbation Summary",
                },
                "columns": [
                    {"id": "slot", "label": {"zh-CN": "槽位", "en-US": "Slot"}},
                    {"id": "label", "label": {"zh-CN": "扰动对象", "en-US": "Target"}},
                    {"id": "shift_pct", "label": {"zh-CN": "扰动", "en-US": "Shift"}, "unit": "%"},
                    {"id": "npv", "label": {"zh-CN": "税后 NPV", "en-US": "NPV"}, "unit": currency},
                    {"id": "delta_npv", "label": {"zh-CN": "ΔNPV", "en-US": "ΔNPV"}, "unit": currency},
                    {"id": "pct_change", "label": {"zh-CN": "相对变化率", "en-US": "Rel %"}, "unit": "%"},
                ],
                "rows": [
                    [
                        spec.slot,
                        spec.label,
                        d,
                        _out_npv(imap, d),
                        _out_delta(imap, d),
                        _out_pct(imap, d),
                    ]
                    for spec, imap in item_results
                    for d in spec.deltas_pct
                ],
            }
        )
    if breakeven_outputs:
        tables.append(
            {
                "id": "breakeven_summary",
                "title": {
                    "zh-CN": "投资临界值与连续安全余量汇总（限本次扫描范围与分辨率）",
                    "en-US": "Breakeven & Continuous Safety Margin Summary (Within Scan Range)",
                },
                "columns": [
                    {"id": "label", "label": {"zh-CN": "对象", "en-US": "Target"}},
                    {"id": "scan_status", "label": {"zh-CN": "扫描结论", "en-US": "Scan Status"}},
                    {"id": "has_uneval", "label": {"zh-CN": "含不可评价区间", "en-US": "Has Unevaluable"}},
                    {"id": "current_quote", "label": {"zh-CN": "当前报价", "en-US": "Current Quote"}},
                    {"id": "adverse_direction", "label": {"zh-CN": "不利方向", "en-US": "Adverse Direction"}},
                    {"id": "threshold_value", "label": {"zh-CN": "门槛值", "en-US": "Threshold"}},
                    {"id": "adverse_threshold", "label": {"zh-CN": "不利临界值", "en-US": "Adverse Threshold"}},
                    {"id": "safety_margin", "label": {"zh-CN": "连续安全余量", "en-US": "Safety Margin"}},
                    {"id": "safety_margin_pct", "label": {"zh-CN": "相对安全余量", "en-US": "Safety Margin (%)"}, "unit": "%"},
                    {"id": "current_passing_interval", "label": {"zh-CN": "当前连续达标区间", "en-US": "Current Passing Interval"}},
                    {"id": "crossings", "label": {"zh-CN": "检测到交点", "en-US": "Detected Crossings"}},
                    {"id": "scan_range", "label": {"zh-CN": "扫描范围", "en-US": "Scan Range"}},
                    {"id": "scan_step", "label": {"zh-CN": "扫描步长", "en-US": "Scan Step"}},
                    {"id": "tolerance", "label": {"zh-CN": "收敛容差", "en-US": "Tolerance"}},
                    {"id": "min_passing", "label": {"zh-CN": "扫描内最低达标", "en-US": "Min Passing"}},
                    {"id": "max_passing", "label": {"zh-CN": "扫描内最高达标", "en-US": "Max Passing"}},
                ],
                "rows": [
                    [
                        b["label"],
                        b["scan_status"],
                        b["has_unevaluable_intervals"],
                        b["current_quote"],
                        b["adverse_direction"],
                        b["threshold_value"],
                        b["adverse_threshold"],
                        b["current_safety_margin"],
                        b["current_safety_margin_pct"],
                        (
                            f"[{b['current_passing_interval']['start']:.6g}, "
                            f"{b['current_passing_interval']['end']:.6g}]"
                            if b["current_passing_interval"] is not None
                            else None
                        ),
                        (
                            ", ".join(f"{c:.6g}" for c in b["crossings"])
                            if b["crossings"]
                            else None
                        ),
                        f"[{b['scan_range'][0]:.6g}, {b['scan_range'][1]:.6g}]",
                        b["scan_step"],
                        b["tolerance"],
                        b["min_passing_value_in_scan"],
                        b["max_passing_value_in_scan"],
                    ]
                    for b in breakeven_outputs
                ],
            }
        )
    if infeasible_scenarios:
        tables.append(
            {
                "id": "infeasible_scenarios",
                "title": {
                    "zh-CN": "不可执行扰动档位披露（未改写税务声明，对应矩阵单元置空）",
                    "en-US": "Infeasible Perturbed Scenarios Disclosure (Cells Set to null)",
                },
                "columns": [
                    {"id": "scenario", "label": {"zh-CN": "扰动场景", "en-US": "Scenario"}},
                    {"id": "energy_price_delta_pct", "label": {"zh-CN": "能源价格", "en-US": "Energy"}, "unit": "%"},
                    {"id": "capex_delta_pct", "label": {"zh-CN": "建设造价", "en-US": "CAPEX"}, "unit": "%"},
                    {"id": "om_delta_pct", "label": {"zh-CN": "运维费用", "en-US": "O&M"}, "unit": "%"},
                    {"id": "discount_rate_delta_pp", "label": {"zh-CN": "折现率", "en-US": "Discount"}, "unit": "pp"},
                    {"id": "reason", "label": {"zh-CN": "不可执行原因", "en-US": "Reason"}},
                ],
                "rows": [
                    [
                        row["scenario"],
                        row["energy_price_delta_pct"],
                        row["capex_delta_pct"],
                        row["om_delta_pct"],
                        row["discount_rate_delta_pp"],
                        row["reason"],
                    ]
                    for row in infeasible_scenarios
                ],
            }
        )

    irr_summary_zh = f"{round(base_irr_pct, 2)}%" if base_irr_pct is not None else "无唯一正实根"
    irr_summary_en = f"{round(base_irr_pct, 2)}%" if base_irr_pct is not None else "N/A"
    static_zh = f" {_STATIC_BASE_ZH}" if has_static_legacy_baseline else ""
    static_en = f" {_STATIC_BASE_EN}" if has_static_legacy_baseline else ""
    mode_zh = "双任务增量模式" if dual_mode else "单任务模式"
    mode_en = "dual-task incremental mode" if dual_mode else "single-task mode"
    driver_zh = (
        f"最敏感单因素为「{top_driver['label']['zh-CN']}」，"
        f"税后 NPV 极差 {round(top_driver['npv_swing'], 2)} {currency}。"
        if top_driver["npv_swing"] is not None
        else ""
    )
    driver_en = (
        f"Top driver: {top_driver['label']['en-US']} "
        f"(range {round(top_driver['npv_swing'], 2)} {currency}). "
        if top_driver["npv_swing"] is not None
        else ""
    )
    infeas_zh = (
        f"另有 {len(infeasible_scenarios)} 个扰动档位因不满足已声明财税规则而不可执行，"
        "对应单元已置空并在「不可执行扰动档位披露」表中列明原因。"
        if infeasible_scenarios
        else ""
    )
    infeas_en = (
        f"{len(infeasible_scenarios)} perturbed scenario(s) violated declared tax constraints; "
        "their cells are left null and itemized in the Infeasible Perturbed Scenarios table. "
        if infeasible_scenarios
        else ""
    )

    report: dict[str, Any] = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": {
            "zh-CN": "固定装机、原调度下的财务敏感性",
            "en-US": "Financial Sensitivity (Fixed Sizing & Baseline Dispatch)",
        },
        "evaluator": PLUGIN_REF,
        "summary": {
            "zh-CN": (
                f"模式：{mode_zh}。基准税后 NPV：{round(base_npv, 2)} {currency}，"
                f"基准税后 IRR：{irr_summary_zh}。{driver_zh}{infeas_zh}{static_zh}注：{_CAVEAT_ZH}"
            ),
            "en-US": (
                f"Mode: {mode_en}. Baseline after-tax NPV: {round(base_npv, 2)} {currency}, "
                f"baseline after-tax IRR: {irr_summary_en}. "
                f"{driver_en}{infeas_en}{static_en}Note: {_CAVEAT_EN}"
            ),
        },
        "metrics": [
            {
                "id": "base_after_tax_npv",
                "label": {"zh-CN": "基准税后净现值（NPV）", "en-US": "Baseline After-Tax NPV"},
                "value": str(base_res.npv),
                "unit": currency,
            },
            {
                "id": "base_after_tax_irr_pct",
                "label": {"zh-CN": "基准税后内部收益率（IRR）", "en-US": "Baseline After-Tax IRR"},
                "value": base_irr_pct,
                "unit": "%",
            },
            {
                "id": "npv_energy_price_swing_pct",
                "label": {"zh-CN": "能源价格税后 NPV 相对摆幅", "en-US": "Energy Price NPV Swing"},
                "value": factor_stats["energy_price"]["npv_swing_pct"],
                "unit": "%",
            },
            {
                "id": "npv_capex_swing_pct",
                "label": {"zh-CN": "建设造价税后 NPV 相对摆幅", "en-US": "CAPEX NPV Swing"},
                "value": factor_stats["capex"]["npv_swing_pct"],
                "unit": "%",
            },
            {
                "id": "npv_om_swing_pct",
                "label": {"zh-CN": "运维费用税后 NPV 相对摆幅", "en-US": "O&M NPV Swing"},
                "value": factor_stats["om"]["npv_swing_pct"],
                "unit": "%",
            },
            {
                "id": "npv_discount_rate_swing_pct",
                "label": {"zh-CN": "折现率税后 NPV 相对摆幅", "en-US": "Discount Rate NPV Swing"},
                "value": factor_stats["discount_rate"]["npv_swing_pct"],
                "unit": "%",
            },
        ],
        "charts": charts,
        "tables": tables,
        "extensions": {
            "ies.financial_sensitivity": {
                "mode": "dual_task_incremental" if dual_mode else "single_task",
                "static_baseline_disclosure": has_static_legacy_baseline,
                "assumptions": {
                    "fixed_sizing": True,
                    "fixed_dispatch": True,
                    "bypass_comparison_in_dual_mode": dual_mode,
                    "near_zero_npv_threshold": near_zero,
                    "note_zh_cn": _CAVEAT_ZH,
                    "note_en_us": _CAVEAT_EN,
                },
                "currency": currency,
                "base_discount_rate": str(cand_base.base_discount_rate),
                "baseline": {
                    "after_tax_npv": str(base_res.npv),
                    "after_tax_irr": base_res.irr,
                    "after_tax_irr_pct": base_irr_pct,
                    "irr_status": base_res.irr_status,
                    "static_payback": base_res.static_payback,
                    "dynamic_payback": base_res.dynamic_payback,
                },
                "grids": {
                    "capex_deltas_pct": list(capex_grid),
                    "om_deltas_pct": list(om_grid),
                    "energy_price_deltas_pct": list(energy_grid),
                    "discount_rate_deltas_pp": list(dr_grid),
                },
                "tornado": [
                    {
                        "key": item["key"],
                        "low_delta_npv": item["low_delta_npv"],
                        "high_delta_npv": item["high_delta_npv"],
                        "npv_swing": item["npv_swing"],
                        "monotonicity": item["monotonicity"],
                        "interior_extremum": item["interior_extremum"],
                    }
                    for item in ranked_entries
                ],
                "available_carriers": list(cand_base.available_carriers()),
                "target_irr_pct": global_target_irr_pct,
                "breakeven": breakeven_outputs,
                "scenarios_evaluated": len(memo),
                "infeasible_scenarios": infeasible_scenarios,
            }
        },
    }

    work_out.mkdir(parents=True, exist_ok=True)
    (work_out / "evaluation_report.json").write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    evaluate(work_in, work_out)


if __name__ == "__main__":
    main()
