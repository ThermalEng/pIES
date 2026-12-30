"""Official `ies.evaluator.financial_sensitivity@1.0.0` evaluator CLI (zero SDK).

Recomputes the complete forward tax engine (VAT credit pools, surtaxes, depreciation
tax shields, corporate income tax & loss carryforwards, salvage recoveries, after-tax
NPV and IRR) in memory over pre-aggregated base quantities from fixed sizing and
baseline dispatch flows.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from _ies_shared.forward_evaluator import ForwardFinanceBase, ScenarioEvaluation

PLUGIN_REF = "ies.evaluator.financial_sensitivity@1.0.0"

DEFAULT_CAPEX_DELTAS_PCT: tuple[float, ...] = (-20.0, -10.0, 0.0, 10.0, 20.0)
DEFAULT_OM_DELTAS_PCT: tuple[float, ...] = (-20.0, -10.0, 0.0, 10.0, 20.0)
DEFAULT_ENERGY_PRICE_DELTAS_PCT: tuple[float, ...] = (-20.0, -10.0, 0.0, 10.0, 20.0)
DEFAULT_DISCOUNT_RATE_DELTAS_PP: tuple[float, ...] = (-2.0, -1.0, 0.0, 1.0, 2.0)

_ALLOWED_PARAM_KEYS = frozenset(
    {
        "capex_deltas_pct",
        "om_deltas_pct",
        "energy_price_deltas_pct",
        "discount_rate_deltas_pp",
    }
)

_FACTOR_META: tuple[tuple[str, dict[str, str], str, str], ...] = (
    (
        "energy_price",
        {
            "zh-CN": "能源价格（含需量费）",
            "en-US": "Energy Price (incl. Demand)",
        },
        "Energy Price / 能源价格",
        "%",
    ),
    (
        "capex",
        {
            "zh-CN": "建设造价（CAPEX）",
            "en-US": "Construction CAPEX",
        },
        "CAPEX / 建设造价",
        "%",
    ),
    (
        "om",
        {
            "zh-CN": "运维费用（O&M）",
            "en-US": "Maintenance / O&M",
        },
        "O&M / 运维费用",
        "%",
    ),
    (
        "discount_rate",
        {
            "zh-CN": "折现率",
            "en-US": "Discount Rate",
        },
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


@dataclass(frozen=True, slots=True)
class _ScenarioOutcome:
    result: ScenarioEvaluation | None
    error: str | None = None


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
                f"parameter {name}[{idx}]={val} out of allowed range [{min_value}, {max_value}]"
            )
        values.append(0.0 if val == 0.0 else val)
    deduped = tuple(sorted(set(values)))
    if len(deduped) < 2:
        raise ValueError(f"parameter {name!r} must contain at least 2 distinct values")
    if len(deduped) > 21:
        raise ValueError(f"parameter {name!r} must contain at most 21 values")
    return deduped


def _load_params(work_in: Path) -> dict[str, tuple[float, ...]]:
    param_path = work_in / "parameters.json"
    raw = _read_json(param_path) if param_path.is_file() else {}
    if not isinstance(raw, Mapping):
        raise ValueError("parameters.json must be a JSON object")
    unknown = sorted(set(raw) - _ALLOWED_PARAM_KEYS)
    if unknown:
        raise ValueError(f"Unknown parameters for {PLUGIN_REF}: {unknown!r}")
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


def evaluate(work_in: Path, work_out: Path) -> dict[str, Any]:
    """Run full forward tax-engine sensitivity sweep and emit `evaluation_report.json`."""
    solution = _read_json(work_in / "solution.json")
    if not isinstance(solution, Mapping):
        raise ValueError("financial_sensitivity /work/in/solution.json must be a JSON object")
    summary = solution.get("solver_summary") or {}
    if not summary.get("has_feasible_solution"):
        raise ValueError(
            f"{PLUGIN_REF} cannot evaluate non-feasible engineering solution "
            f"(math_status={summary.get('math_status')!r})"
        )

    request_raw = _read_json(work_in / "request.json")
    if not isinstance(request_raw, Mapping):
        raise ValueError("financial_sensitivity /work/in/request.json must be a JSON object")

    params = _load_params(work_in)
    capex_grid = params["capex_deltas_pct"]
    om_grid = params["om_deltas_pct"]
    energy_grid = params["energy_price_deltas_pct"]
    dr_grid = params["discount_rate_deltas_pp"]

    base = ForwardFinanceBase.from_stage_input(solution, request_raw, work_in=work_in)
    currency = base.finance.currency

    memo: dict[tuple[float, float, float, float], _ScenarioOutcome] = {}
    infeasible_scenarios: list[dict[str, Any]] = []

    # Baseline 0% / 0 pp MUST succeed (fatal on error, exact parity with ies.evaluator.finance@1.3.2)
    base_res = base.evaluate_scenario(
        capex_scale=1.0,
        om_scale=1.0,
        energy_price_scale=1.0,
        discount_rate_delta_pp=0.0,
    )
    memo[(0.0, 0.0, 0.0, 0.0)] = _ScenarioOutcome(result=base_res, error=None)

    def eval_point(
        capex_pct: float = 0.0,
        om_pct: float = 0.0,
        energy_pct: float = 0.0,
        dr_pp: float = 0.0,
    ) -> _ScenarioOutcome:
        key = (capex_pct, om_pct, energy_pct, dr_pp)
        cached = memo.get(key)
        if cached is not None:
            return cached
        try:
            if capex_pct == 0.0 and om_pct == 0.0 and energy_pct == 0.0 and dr_pp != 0.0:
                res = base.evaluate_discount_only(base_res, discount_rate_delta_pp=dr_pp)
            else:
                res = base.evaluate_scenario(
                    capex_scale=_pct_to_scale(capex_pct),
                    om_scale=_pct_to_scale(om_pct),
                    energy_price_scale=_pct_to_scale(energy_pct),
                    discount_rate_delta_pp=dr_pp,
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

    # 1D sweeps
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

    # 2D matrix: Energy Price (rows) x CAPEX (columns)
    matrix_results: dict[tuple[float, float], _ScenarioOutcome] = {
        (ep, cx): eval_point(capex_pct=cx, energy_pct=ep)
        for ep in energy_grid
        for cx in capex_grid
    }

    # Compute 1D tornado statistics (exact Decimal differences; infeasible points excluded, never faked)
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
            min_npv_dec = min(valid_npv_decs)
            max_npv_dec = max(valid_npv_decs)
            swing_dec = max_npv_dec - min_npv_dec
            swing: float | None = float(swing_dec)
            swing_pct: float | None = (
                None
                if abs(base_npv) <= 1e-9
                else round(float(swing_dec / abs(base_npv_dec) * Decimal("100")), 4)
            )
        else:
            swing = None
            swing_pct = None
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

    # Chart 1: 1D Tornado sensitivity bar chart ranked by descending NPV swing
    tornado_chart = {
        "id": "npv_tornado_swing",
        "title": {
            "zh-CN": "单因素税后 NPV 龙卷风敏感性（固定装机、原调度）",
            "en-US": "1D After-Tax NPV Tornado Sensitivity (Fixed Sizing & Baseline Dispatch)",
        },
        "x_label": {
            "zh-CN": "敏感性因素（按 NPV 变动幅度降序）",
            "en-US": "Sensitivity Factor (Ranked by NPV Swing)",
        },
        "y_label": {
            "zh-CN": "相对基准税后 NPV 变化量",
            "en-US": "After-Tax NPV Change vs. Baseline",
        },
        "y_unit": currency,
        "chart_type": "bar",
        "x_values": [item["axis_label"] for item in ranked_entries],
        "series": [
            {
                "id": "low_perturbation_delta_npv",
                "label": {
                    "zh-CN": "下限扰动档 ΔNPV",
                    "en-US": "Low-Shift ΔNPV",
                },
                "unit": currency,
                "values": [item["low_delta_npv"] for item in ranked_entries],
            },
            {
                "id": "high_perturbation_delta_npv",
                "label": {
                    "zh-CN": "上限扰动档 ΔNPV",
                    "en-US": "High-Shift ΔNPV",
                },
                "unit": currency,
                "values": [item["high_delta_npv"] for item in ranked_entries],
            },
            {
                "id": "max_npv_swing",
                "label": {
                    "zh-CN": "全区间税后 NPV 极差",
                    "en-US": "Full-Range After-Tax NPV Swing",
                },
                "unit": currency,
                "values": [item["npv_swing"] for item in ranked_entries],
            },
        ],
    }

    # Chart 2: 1D NPV curves across percentage perturbation levels
    union_pct_grid = sorted(set(energy_grid) | set(capex_grid) | set(om_grid))

    def _outcome_npv(mapping: Mapping[float, _ScenarioOutcome], key: float) -> float | None:
        outcome = mapping.get(key)
        if outcome is None or outcome.result is None:
            return None
        return float(outcome.result.npv)

    curves_chart = {
        "id": "npv_1d_curves",
        "title": {
            "zh-CN": "单因素扰动下的税后 NPV 变化曲线（固定装机、原调度）",
            "en-US": "1D After-Tax NPV Curves vs. Perturbation Level (Fixed Sizing & Baseline Dispatch)",
        },
        "x_label": {
            "zh-CN": "相对基准扰动幅度",
            "en-US": "Perturbation Relative to Baseline",
        },
        "x_unit": "%",
        "y_label": {
            "zh-CN": "税后净现值（NPV）",
            "en-US": "After-Tax NPV",
        },
        "y_unit": currency,
        "chart_type": "line",
        "x_values": union_pct_grid,
        "series": [
            {
                "id": "energy_price_npv",
                "label": {
                    "zh-CN": "能源价格（含需量费）",
                    "en-US": "Energy Price (incl. Demand)",
                },
                "unit": currency,
                "values": [_outcome_npv(one_d_results["energy_price"], x) for x in union_pct_grid],
            },
            {
                "id": "capex_npv",
                "label": {
                    "zh-CN": "建设造价（CAPEX）",
                    "en-US": "Construction CAPEX",
                },
                "unit": currency,
                "values": [_outcome_npv(one_d_results["capex"], x) for x in union_pct_grid],
            },
            {
                "id": "om_npv",
                "label": {
                    "zh-CN": "运维费用（O&M）",
                    "en-US": "Maintenance / O&M",
                },
                "unit": currency,
                "values": [_outcome_npv(one_d_results["om"], x) for x in union_pct_grid],
            },
        ],
    }

    # Chart 3: 1D NPV curve across effective discount rates
    effective_rates_pct = [
        float(one_d_results["discount_rate"][d].result.discount_rate * Decimal("100"))  # type: ignore[union-attr]
        if one_d_results["discount_rate"][d].result is not None
        else float((base.base_discount_rate + Decimal(str(d)) / Decimal("100")) * Decimal("100"))
        for d in dr_grid
    ]
    discount_rate_chart = {
        "id": "npv_discount_rate_curve",
        "title": {
            "zh-CN": "折现率变化下的税后 NPV 曲线（固定装机、原调度）",
            "en-US": "After-Tax NPV vs. Discount Rate (Fixed Sizing & Baseline Dispatch)",
        },
        "x_label": {
            "zh-CN": "折现率",
            "en-US": "Discount Rate",
        },
        "x_unit": "%",
        "y_label": {
            "zh-CN": "税后净现值（NPV）",
            "en-US": "After-Tax NPV",
        },
        "y_unit": currency,
        "chart_type": "line",
        "x_values": effective_rates_pct,
        "series": [
            {
                "id": "discount_rate_npv",
                "label": {
                    "zh-CN": "税后净现值（NPV）",
                    "en-US": "After-Tax NPV",
                },
                "unit": currency,
                "values": [_outcome_npv(one_d_results["discount_rate"], d) for d in dr_grid],
            }
        ],
    }

    # Table 1: Single-factor tornado summary ranked by NPV swing
    tornado_table = {
        "id": "tornado_summary",
        "title": {
            "zh-CN": (
                "单因素财务敏感性排序表（固定装机、原调度；"
                "当调价跨过边际成本切换阈值时请使用配方 1 锁容重调度）"
            ),
            "en-US": (
                "1D Financial Sensitivity Summary (Fixed Sizing & Baseline Dispatch; "
                "re-solve via Recipe 1 locked-capacity re-dispatch if tariffs cross dispatch thresholds)"
            ),
        },
        "columns": [
            {"id": "factor", "label": {"zh-CN": "敏感性因素", "en-US": "Factor"}},
            {"id": "low_shift", "label": {"zh-CN": "下限扰动", "en-US": "Low Shift"}},
            {"id": "high_shift", "label": {"zh-CN": "上限扰动", "en-US": "High Shift"}},
            {
                "id": "low_npv",
                "label": {"zh-CN": "下限税后 NPV", "en-US": "Low After-Tax NPV"},
                "unit": currency,
            },
            {
                "id": "base_npv",
                "label": {"zh-CN": "基准税后 NPV", "en-US": "Base After-Tax NPV"},
                "unit": currency,
            },
            {
                "id": "high_npv",
                "label": {"zh-CN": "上限税后 NPV", "en-US": "High After-Tax NPV"},
                "unit": currency,
            },
            {
                "id": "npv_swing",
                "label": {"zh-CN": "税后 NPV 极差", "en-US": "After-Tax NPV Swing"},
                "unit": currency,
            },
            {
                "id": "npv_swing_pct",
                "label": {"zh-CN": "相对基准 NPV 摆幅", "en-US": "NPV Swing vs. Base"},
                "unit": "%",
            },
            {
                "id": "low_irr_pct",
                "label": {"zh-CN": "下限税后 IRR", "en-US": "Low After-Tax IRR"},
                "unit": "%",
            },
            {
                "id": "base_irr_pct",
                "label": {"zh-CN": "基准税后 IRR", "en-US": "Base After-Tax IRR"},
                "unit": "%",
            },
            {
                "id": "high_irr_pct",
                "label": {"zh-CN": "上限税后 IRR", "en-US": "High After-Tax IRR"},
                "unit": "%",
            },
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
                item["low_irr_pct"],
                base_irr_pct,
                item["high_irr_pct"],
            ]
            for item in ranked_entries
        ],
    }

    # Table 2 & Table 3: 2D Energy Price x CAPEX After-Tax NPV & IRR Matrices
    npv_matrix_columns: list[dict[str, Any]] = [
        {
            "id": "energy_price_delta_pct",
            "label": {
                "zh-CN": "能源价格 \\ 建设造价",
                "en-US": "Energy Price \\ CAPEX",
            },
            "unit": "%",
        }
    ]
    irr_matrix_columns: list[dict[str, Any]] = [
        {
            "id": "energy_price_delta_pct",
            "label": {
                "zh-CN": "能源价格 \\ 建设造价",
                "en-US": "Energy Price \\ CAPEX",
            },
            "unit": "%",
        }
    ]
    for idx, cx in enumerate(capex_grid):
        shift_str = _fmt_shift(cx, "%")
        npv_matrix_columns.append(
            {
                "id": f"capex_{idx}",
                "label": {
                    "zh-CN": f"造价 {shift_str}",
                    "en-US": f"CAPEX {shift_str}",
                },
                "unit": currency,
            }
        )
        irr_matrix_columns.append(
            {
                "id": f"capex_{idx}",
                "label": {
                    "zh-CN": f"造价 {shift_str}",
                    "en-US": f"CAPEX {shift_str}",
                },
                "unit": "%",
            }
        )

    npv_matrix_rows: list[list[Any]] = []
    irr_matrix_rows: list[list[Any]] = []
    for ep in energy_grid:
        row_label = _fmt_shift(ep, "%")
        npv_matrix_rows.append(
            [row_label]
            + [
                None
                if matrix_results[(ep, cx)].result is None
                else float(matrix_results[(ep, cx)].result.npv)  # type: ignore[union-attr]
                for cx in capex_grid
            ]
        )
        irr_matrix_rows.append(
            [row_label] + [_irr_pct(matrix_results[(ep, cx)].result) for cx in capex_grid]
        )

    npv_matrix_table = {
        "id": "matrix_energy_price_x_capex_npv",
        "title": {
            "zh-CN": "能源价格 × 建设造价 二维税后 NPV 矩阵（固定装机、原调度）",
            "en-US": "2D After-Tax NPV Matrix: Energy Price × CAPEX (Fixed Sizing & Baseline Dispatch)",
        },
        "columns": npv_matrix_columns,
        "rows": npv_matrix_rows,
    }
    irr_matrix_table = {
        "id": "matrix_energy_price_x_capex_irr",
        "title": {
            "zh-CN": "能源价格 × 建设造价 二维税后 IRR 矩阵（固定装机、原调度）",
            "en-US": "2D After-Tax IRR Matrix: Energy Price × CAPEX (Fixed Sizing & Baseline Dispatch)",
        },
        "columns": irr_matrix_columns,
        "rows": irr_matrix_rows,
    }

    tables: list[dict[str, Any]] = [tornado_table, npv_matrix_table, irr_matrix_table]
    if infeasible_scenarios:
        tables.append(
            {
                "id": "infeasible_scenarios",
                "title": {
                    "zh-CN": "不可执行扰动档位披露（未改写税务声明，对应矩阵单元置空）",
                    "en-US": (
                        "Infeasible Perturbed Scenarios Disclosure "
                        "(Declared Tax Rules Unmodified; Cells Set to null)"
                    ),
                },
                "columns": [
                    {"id": "scenario", "label": {"zh-CN": "扰动场景", "en-US": "Scenario"}},
                    {
                        "id": "energy_price_delta_pct",
                        "label": {"zh-CN": "能源价格扰动", "en-US": "Energy Price Shift"},
                        "unit": "%",
                    },
                    {
                        "id": "capex_delta_pct",
                        "label": {"zh-CN": "建设造价扰动", "en-US": "CAPEX Shift"},
                        "unit": "%",
                    },
                    {
                        "id": "om_delta_pct",
                        "label": {"zh-CN": "运维费用扰动", "en-US": "O&M Shift"},
                        "unit": "%",
                    },
                    {
                        "id": "discount_rate_delta_pp",
                        "label": {"zh-CN": "折现率扰动", "en-US": "Discount Rate Shift"},
                        "unit": "pp",
                    },
                    {"id": "reason", "label": {"zh-CN": "不可执行原因", "en-US": "Failure Reason"}},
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

    irr_summary_zh = (
        f"{round(base_irr_pct, 2)}%" if base_irr_pct is not None else "无唯一正实根"
    )
    irr_summary_en = (
        f"{round(base_irr_pct, 2)}%" if base_irr_pct is not None else "N/A"
    )
    if top_driver["npv_swing"] is not None:
        top_swing_pct_str = (
            f"（相对基准 {top_driver['npv_swing_pct']}%）"
            if top_driver["npv_swing_pct"] is not None
            else ""
        )
        top_swing_pct_en = (
            f" ({top_driver['npv_swing_pct']}% of |base NPV|)"
            if top_driver["npv_swing_pct"] is not None
            else ""
        )
        driver_zh = (
            f"最敏感单因素为「{top_driver['label']['zh-CN']}」，"
            f"税后 NPV 极差 {round(top_driver['npv_swing'], 2)} {currency}{top_swing_pct_str}。"
        )
        driver_en = (
            f"Top sensitivity driver: {top_driver['label']['en-US']} "
            f"(after-tax NPV swing {round(top_driver['npv_swing'], 2)} {currency}{top_swing_pct_en}). "
        )
    else:
        driver_zh = ""
        driver_en = ""

    infeas_zh = (
        f"另有 {len(infeasible_scenarios)} 个扰动档位因不满足已声明财税规则（如留抵退税超额）而不可执行，"
        f"对应单元格已置空并在「不可执行扰动档位披露」表中列明原因。"
        if infeasible_scenarios
        else ""
    )
    infeas_en = (
        f"{len(infeasible_scenarios)} perturbed scenario(s) violated declared tax constraints "
        f"(e.g. declared VAT credit refund exceeding available credit); their cells are left null "
        f"and itemized in the Infeasible Perturbed Scenarios Disclosure table. "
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
                f"基准税后 NPV：{round(base_npv, 2)} {currency}，基准税后 IRR：{irr_summary_zh}。"
                f"{driver_zh}{infeas_zh}注：{_CAVEAT_ZH}"
            ),
            "en-US": (
                f"Baseline after-tax NPV: {round(base_npv, 2)} {currency}, "
                f"baseline after-tax IRR: {irr_summary_en}. "
                f"{driver_en}{infeas_en}Note: {_CAVEAT_EN}"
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
                "label": {
                    "zh-CN": "能源价格税后 NPV 相对摆幅",
                    "en-US": "Energy Price After-Tax NPV Swing",
                },
                "value": factor_stats["energy_price"]["npv_swing_pct"],
                "unit": "%",
            },
            {
                "id": "npv_capex_swing_pct",
                "label": {
                    "zh-CN": "建设造价税后 NPV 相对摆幅",
                    "en-US": "CAPEX After-Tax NPV Swing",
                },
                "value": factor_stats["capex"]["npv_swing_pct"],
                "unit": "%",
            },
            {
                "id": "npv_om_swing_pct",
                "label": {
                    "zh-CN": "运维费用税后 NPV 相对摆幅",
                    "en-US": "O&M After-Tax NPV Swing",
                },
                "value": factor_stats["om"]["npv_swing_pct"],
                "unit": "%",
            },
            {
                "id": "npv_discount_rate_swing_pct",
                "label": {
                    "zh-CN": "折现率税后 NPV 相对摆幅",
                    "en-US": "Discount Rate After-Tax NPV Swing",
                },
                "value": factor_stats["discount_rate"]["npv_swing_pct"],
                "unit": "%",
            },
        ],
        "charts": [tornado_chart, curves_chart, discount_rate_chart],
        "tables": tables,
        "extensions": {
            "ies.financial_sensitivity": {
                "assumptions": {
                    "fixed_sizing": True,
                    "fixed_dispatch": True,
                    "note_zh_cn": _CAVEAT_ZH,
                    "note_en_us": _CAVEAT_EN,
                },
                "currency": currency,
                "base_discount_rate": str(base.base_discount_rate),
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
