"""ies.evaluator.incremental_finance@1.0.0 — Retrofit Incremental Financial Evaluator.

Consumes two independent sealed tasks under `/work/in/tasks/0/` (candidate) and
`/work/in/tasks/1/` (baseline), enforces the 5-point financial gate (currency,
evaluation horizon, strict original discount_rate equality, standalone cashflow
extraction preventing double-differencing), computes incremental after-tax NPV,
6-state IRR, static/dynamic payback, CAPEX delta, and optional CO2 reduction,
and emits bilingual `ies.evaluation-report@1.0.0`.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

EVALUATOR_REF = "ies.evaluator.incremental_finance@1.0.0"


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _to_decimal(value: Any, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Missing or invalid numeric field {field}: {value!r}")
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid decimal for {field}: {value!r}") from exc
    if not d.is_finite():
        raise ValueError(f"Non-finite decimal for {field}: {value!r}")
    return d


def _extract_standalone_cashflows(fin_eval: Mapping[str, Any], label: str) -> tuple[list[float], bool]:
    """Extract standalone after-tax cashflows and report whether legacy difference mode was bypassed."""
    comparison = fin_eval.get("comparison")
    comp_mode = (
        str(comparison.get("mode") or "standalone")
        if isinstance(comparison, Mapping)
        else "standalone"
    )
    bypassed_difference = comp_mode == "difference"

    if not bypassed_difference:
        flows = fin_eval.get("annual_net_flows")
        if isinstance(flows, list) and flows:
            return [
                float(_to_decimal(v, f"{label}.annual_net_flows[{i}]"))
                for i, v in enumerate(flows)
            ], False

    net_cf = fin_eval.get("net_cashflows")
    if isinstance(net_cf, list) and net_cf:
        if isinstance(net_cf[0], Mapping):
            for key in ("standalone_net_cashflow", "project_net_cashflow", "net_cashflow", "value"):
                if key in net_cf[0]:
                    return [
                        float(_to_decimal(row.get(key), f"{label}.net_cashflows[{i}].{key}"))
                        for i, row in enumerate(net_cf)
                    ], bypassed_difference
        else:
            return [
                float(_to_decimal(v, f"{label}.net_cashflows[{i}]"))
                for i, v in enumerate(net_cf)
            ], bypassed_difference

    eval_block = fin_eval.get("evaluation")
    rows = eval_block.get("rows") if isinstance(eval_block, Mapping) else None
    if isinstance(rows, list) and rows and isinstance(rows[0], Mapping):
        for key in ("standalone_net_cashflow", "project_net_cashflow", "candidate_net_cashflow"):
            if key in rows[0]:
                return [
                    float(_to_decimal(row.get(key), f"{label}.evaluation.rows[{i}].{key}"))
                    for i, row in enumerate(rows)
                ], bypassed_difference

    raise ValueError(
        f"{label} cannot extract standalone cashflows (comparison.mode={comp_mode!r}); "
        "double-differencing is forbidden"
    )


def _npv(cashflows: list[float], rate: float) -> float:
    return sum(cf / ((1.0 + rate) ** t) for t, cf in enumerate(cashflows))


def _solve_irr_6state(cashflows: list[float]) -> tuple[float | None, str]:
    """Compute IRR with strict 6-state classification.

    States: normal | no_solution | multiple | degenerate | out_of_domain | numeric_failure.
    """
    if not cashflows or all(abs(c) <= 1e-12 for c in cashflows):
        return None, "degenerate"
    non_zero = [c for c in cashflows if abs(c) > 1e-12]
    if all(c > 0 for c in non_zero) or all(c < 0 for c in non_zero):
        return None, "no_solution"

    # Grid scan across (-0.99, 10.0] to detect all real roots and catch multiple roots
    grid = [-0.99 + i * 0.01 for i in range(199)] + [1.0 + i * 0.05 for i in range(181)]
    roots: list[float] = []
    prev_r = grid[0]
    prev_v = _npv(cashflows, prev_r)
    for r in grid[1:]:
        v = _npv(cashflows, r)
        if not math.isfinite(v):
            prev_r, prev_v = r, v
            continue
        if abs(v) <= 1e-9:
            roots.append(r)
        elif math.isfinite(prev_v) and prev_v * v < 0.0:
            lo, hi = prev_r, r
            f_lo = prev_v
            for _ in range(80):
                mid = 0.5 * (lo + hi)
                f_mid = _npv(cashflows, mid)
                if abs(f_mid) <= 1e-11 or abs(hi - lo) <= 1e-12:
                    lo = hi = mid
                    break
                if f_lo * f_mid <= 0.0:
                    hi = mid
                else:
                    lo, f_lo = mid, f_mid
            roots.append(0.5 * (lo + hi))
        prev_r, prev_v = r, v

    # Deduplicate roots within 1e-5
    unique_roots: list[float] = []
    for rt in sorted(roots):
        if not unique_roots or abs(rt - unique_roots[-1]) > 1e-5:
            unique_roots.append(rt)

    if len(unique_roots) == 0:
        return None, "no_solution"
    if len(unique_roots) > 1:
        return None, "multiple"
    root = unique_roots[0]
    if root <= -0.99 or root >= 10.0:
        return None, "out_of_domain"
    return root, "normal"


def _payback(cashflows: list[float], *, discount_rate: float | None = None) -> tuple[float | None, str]:
    discounted = [
        cf if discount_rate is None else cf / ((1.0 + discount_rate) ** t)
        for t, cf in enumerate(cashflows)
    ]
    if not discounted:
        return None, "not_applicable"
    if all(v >= -1e-12 for v in discounted):
        return 0.0, "immediate"
    cum = 0.0
    for t, val in enumerate(discounted):
        prev_cum = cum
        cum += val
        if t > 0 and prev_cum < 0.0 <= cum and val > 1e-12:
            frac = -prev_cum / val
            return round((t - 1) + frac, 6), "achieved"
    return None, "not_recovered"


_ENERGY_TO_KWH: dict[str, float] = {
    "kWh": 1.0,
    "kwh": 1.0,
    "MWh": 1000.0,
    "mwh": 1000.0,
    "Wh": 1e-3,
    "wh": 1e-3,
    "J": 1.0 / 3_600_000.0,
    "MJ": 1.0 / 3.6,
    "GJ": 1000.0 / 3.6,
}

_POWER_TO_KW: dict[str, float] = {
    "kW": 1.0,
    "kw": 1.0,
    "MW": 1000.0,
    "mw": 1000.0,
    "W": 1e-3,
    "w": 1e-3,
}


def _series_to_kwh(values: Any, unit: str, step_hours: float) -> float | None:
    if not isinstance(values, list) or not values:
        return None
    total = 0.0
    for item in values:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            return None
        total += float(item)
    if unit in _ENERGY_TO_KWH:
        return total * _ENERGY_TO_KWH[unit]
    if unit in _POWER_TO_KW:
        return total * _POWER_TO_KW[unit] * step_hours
    return None


def _extract_purchased_energy_kwh(
    slot_dir: Path,
    fin_eval: Mapping[str, Any],
) -> tuple[float | None, dict[str, float]]:
    """Extract total external purchased energy (kWh) and optional per-carrier breakdown."""
    by_carrier: dict[str, float] = {}
    raw_by_carrier = fin_eval.get("purchased_energy_by_carrier_kwh")
    if isinstance(raw_by_carrier, Mapping):
        carrier_valid = True
        for carrier, raw_val in sorted(raw_by_carrier.items()):
            if (
                isinstance(raw_val, (int, float))
                and not isinstance(raw_val, bool)
                and math.isfinite(raw_val)
            ):
                by_carrier[str(carrier)] = float(raw_val)
            else:
                carrier_valid = False
                break
        if not carrier_valid:
            by_carrier = {}

    for key in ("purchased_energy_kwh", "total_purchased_energy_kwh"):
        raw_total = fin_eval.get(key)
        if (
            isinstance(raw_total, (int, float))
            and not isinstance(raw_total, bool)
            and math.isfinite(raw_total)
        ):
            return float(raw_total), by_carrier
    if by_carrier:
        return sum(by_carrier.values()), by_carrier

    sol_path = slot_dir / "solution.json"
    if sol_path.is_file():
        sol = _read_json(sol_path)
        req_path = slot_dir / "request.json"
        req = _read_json(req_path) if req_path.is_file() else {}
        time_axis = req.get("time_axis") if isinstance(req.get("time_axis"), Mapping) else {}
        step_s = time_axis.get("step_s")
        step_hours = (
            float(step_s) / 3600.0
            if isinstance(step_s, (int, float)) and not isinstance(step_s, bool) and step_s > 0
            else 1.0
        )
        artifact = req.get("artifact") if isinstance(req.get("artifact"), Mapping) else {}
        devices_raw = artifact.get("devices")
        if not isinstance(devices_raw, Mapping) and isinstance(artifact.get("canonical_text"), str):
            try:
                parsed_doc = json.loads(artifact["canonical_text"])
            except ValueError:
                parsed_doc = {}
            if isinstance(parsed_doc, Mapping):
                devices_raw = parsed_doc.get("devices")
        devices = devices_raw if isinstance(devices_raw, Mapping) else {}
        models = req.get("device_models") if isinstance(req.get("device_models"), Mapping) else {}
        raw_series = sol.get("series") if isinstance(sol.get("series"), Mapping) else {}

        indexed_series: dict[tuple[str, str], Mapping[str, Any]] = {}
        for sid, entry in raw_series.items():
            if not isinstance(entry, Mapping):
                continue
            inst_id = str(entry.get("instance_id") or (sid.split(".", 1)[0] if "." in sid else ""))
            var_id = str(entry.get("variable_id") or (sid.split(".", 1)[1] if "." in sid else sid))
            indexed_series[(inst_id, var_id)] = entry

        found_any = False
        for inst_id, dev in sorted(devices.items()):
            if not isinstance(dev, Mapping) or dev.get("asset_origin") != "existing":
                continue
            econ = dev.get("economics")
            tariffs = econ.get("energy_tariffs") if isinstance(econ, Mapping) else None
            if not isinstance(tariffs, Mapping):
                continue
            model = models.get(inst_id) if isinstance(models.get(inst_id), Mapping) else {}
            model_ifaces = model.get("interfaces") if isinstance(model.get("interfaces"), Mapping) else {}
            dev_ifaces = dev.get("interfaces") if isinstance(dev.get("interfaces"), Mapping) else {}
            for iface_id, t_entry in sorted(tariffs.items()):
                if not isinstance(t_entry, Mapping) or t_entry.get("direction") != "purchase":
                    continue
                s_entry = indexed_series.get((inst_id, iface_id))
                if s_entry is None:
                    return None, {}
                unit = str(s_entry.get("unit") or "")
                kwh = _series_to_kwh(s_entry.get("values"), unit, step_hours)
                if kwh is None:
                    return None, {}
                carrier = "unknown"
                m_if = model_ifaces.get(iface_id)
                d_if = dev_ifaces.get(iface_id)
                if isinstance(m_if, Mapping) and m_if.get("carrier"):
                    carrier = str(m_if["carrier"])
                elif isinstance(d_if, Mapping) and d_if.get("carrier"):
                    carrier = str(d_if["carrier"])
                by_carrier[carrier] = by_carrier.get(carrier, 0.0) + kwh
                found_any = True
        if found_any:
            return sum(by_carrier.values()), by_carrier

    reports_path = slot_dir / "tier1" / "evaluation_reports.json"
    if reports_path.is_file():
        reports = _read_json(reports_path)
        if isinstance(reports, list):
            for rep in reports:
                if not isinstance(rep, Mapping):
                    continue
                for metric in rep.get("metrics") or ():
                    if isinstance(metric, Mapping) and metric.get("id") == "total_purchased_energy_kwh":
                        val = metric.get("value")
                        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                            return float(val), by_carrier

    return None, {}


def _extract_co2_tonnes(slot_dir: Path) -> float | None:
    reports_path = slot_dir / "tier1" / "evaluation_reports.json"
    if not reports_path.is_file():
        return None
    reports = _read_json(reports_path)
    if not isinstance(reports, list):
        return None
    for rep in reports:
        if not isinstance(rep, Mapping):
            continue
        for metric in rep.get("metrics") or ():
            if isinstance(metric, Mapping) and metric.get("id") == "total_co2_tonnes":
                val = metric.get("value")
                if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                    return float(val)
    return None


def main() -> None:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)

    params_path = work_in / "parameters.json"
    params = _read_json(params_path) if params_path.is_file() else {}
    cand_label = str(params.get("candidate_label") or "改造方案")
    base_label = str(params.get("baseline_label") or "现状基准")

    cand_dir = work_in / "tasks" / "0"
    base_dir = work_in / "tasks" / "1"
    cand_fin = _read_json(cand_dir / "tier1" / "financial_evaluation.json")
    base_fin = _read_json(base_dir / "tier1" / "financial_evaluation.json")

    # 5-point mandatory financial gate (defensive plugin-boundary check)
    cand_currency = str(cand_fin.get("currency") or "")
    base_currency = str(base_fin.get("currency") or "")
    if cand_currency != base_currency or not cand_currency:
        raise ValueError(f"Currency mismatch: candidate={cand_currency!r}, baseline={base_currency!r}")

    cand_horizon = (
        int(cand_fin["construction_period"]),
        int(cand_fin["operation_years"]),
        int(cand_fin["evaluation_years"]),
    )
    base_horizon = (
        int(base_fin["construction_period"]),
        int(base_fin["operation_years"]),
        int(base_fin["evaluation_years"]),
    )
    if cand_horizon != base_horizon:
        raise ValueError(
            f"Evaluation horizon mismatch: candidate={cand_horizon!r}, baseline={base_horizon!r}"
        )

    cand_rate_dec = _to_decimal(cand_fin.get("discount_rate"), "candidate.discount_rate")
    base_rate_dec = _to_decimal(base_fin.get("discount_rate"), "baseline.discount_rate")
    if cand_rate_dec != base_rate_dec:
        raise ValueError(
            f"Original discount_rate mismatch: candidate={cand_rate_dec}, baseline={base_rate_dec}; "
            "re-solve both tasks under a unified discount rate"
        )
    discount_rate = float(cand_rate_dec)

    cand_cf, cand_bypassed_diff = _extract_standalone_cashflows(cand_fin, "candidate")
    base_cf, base_bypassed_diff = _extract_standalone_cashflows(base_fin, "baseline")
    if len(cand_cf) != len(base_cf):
        raise ValueError(
            f"Standalone cashflow length mismatch: candidate={len(cand_cf)}, baseline={len(base_cf)}"
        )

    inc_cf = [c - b for c, b in zip(cand_cf, base_cf, strict=True)]
    cand_npv = _npv(cand_cf, discount_rate)
    base_npv = _npv(base_cf, discount_rate)
    inc_npv = _npv(inc_cf, discount_rate)
    inc_irr, inc_irr_status = _solve_irr_6state(inc_cf)
    inc_static_pb, inc_static_status = _payback(inc_cf, discount_rate=None)
    inc_dyn_pb, inc_dyn_status = _payback(inc_cf, discount_rate=discount_rate)

    cand_capex = float(_to_decimal(cand_fin.get("construction_total"), "candidate.construction_total"))
    base_capex = float(_to_decimal(base_fin.get("construction_total"), "baseline.construction_total"))
    inc_capex = cand_capex - base_capex

    cand_co2 = _extract_co2_tonnes(cand_dir)
    base_co2 = _extract_co2_tonnes(base_dir)
    net_co2_reduction = (
        round(base_co2 - cand_co2, 6)
        if cand_co2 is not None and base_co2 is not None
        else None
    )

    cand_energy_kwh, cand_energy_by_carrier = _extract_purchased_energy_kwh(cand_dir, cand_fin)
    base_energy_kwh, base_energy_by_carrier = _extract_purchased_energy_kwh(base_dir, base_fin)
    has_both_totals = cand_energy_kwh is not None and base_energy_kwh is not None
    has_both_carrier_breakdowns = bool(cand_energy_by_carrier) and bool(base_energy_by_carrier)
    if not has_both_totals:
        purchased_energy_state = "unavailable"
    elif has_both_carrier_breakdowns:
        purchased_energy_state = "complete_by_carrier"
    else:
        purchased_energy_state = "total_only"
    inc_energy_saved_kwh = (
        round(base_energy_kwh - cand_energy_kwh, 6)
        if has_both_totals
        else None
    )
    saved_by_carrier_kwh: dict[str, float | None] = {}
    all_carriers: list[str] = []
    if has_both_carrier_breakdowns:
        all_carriers = sorted(set(cand_energy_by_carrier) | set(base_energy_by_carrier))
        for c in all_carriers:
            c_val = cand_energy_by_carrier.get(c)
            b_val = base_energy_by_carrier.get(c)
            if c_val is not None and b_val is not None:
                saved_by_carrier_kwh[c] = round(b_val - c_val, 6)
            else:
                saved_by_carrier_kwh[c] = None

    legacy_disclosure_zh = ""
    legacy_disclosure_en = ""
    if cand_bypassed_diff or base_bypassed_diff:
        legacy_disclosure_zh = (
            "（注意：已检测到输入任务曾绑定求解期静态基准，本次增量评价已强制绕过旧差额流、"
            "严格基于双方独立计税原始现金流求差；若需更换求解期约束/分成公式引用的基准须重新求解。）"
        )
        legacy_disclosure_en = (
            " (Note: legacy solve-time baseline binding detected; bypassed legacy difference stream "
            "and computed strictly from standalone cashflows. Re-solve if constraint-bound baseline changes.)"
        )

    years = list(range(len(inc_cf)))
    cum_disc = []
    running = 0.0
    for t, cf in enumerate(inc_cf):
        running += cf / ((1.0 + discount_rate) ** t)
        cum_disc.append(round(running, 4))

    irr_pct = round(inc_irr * 100.0, 4) if inc_irr is not None else None

    energy_note_zh = (
        f"，外购能源净节省 = {inc_energy_saved_kwh:,.2f} kWh"
        if inc_energy_saved_kwh is not None
        else ""
    )
    energy_note_en = (
        f", net purchased energy saved = {inc_energy_saved_kwh:,.2f} kWh"
        if inc_energy_saved_kwh is not None
        else ""
    )

    tables: list[dict[str, Any]] = [
        {
            "id": "incremental_summary_table",
            "title": {
                "zh-CN": "有无对比核心指标汇总",
                "en-US": "With-vs-Without Financial Summary",
            },
            "columns": [
                {"id": "item", "label": {"zh-CN": "指标", "en-US": "Indicator"}},
                {"id": "candidate", "label": {"zh-CN": cand_label, "en-US": cand_label}},
                {"id": "baseline", "label": {"zh-CN": base_label, "en-US": base_label}},
                {"id": "incremental", "label": {"zh-CN": "增量（改 - 基）", "en-US": "Incremental"}},
                {"id": "unit", "label": {"zh-CN": "单位", "en-US": "Unit"}},
            ],
            "rows": [
                [
                    {"zh-CN": "建设总投资（CAPEX）", "en-US": "Construction Total (CAPEX)"},
                    round(cand_capex, 4),
                    round(base_capex, 4),
                    round(inc_capex, 4),
                    cand_currency,
                ],
                [
                    {"zh-CN": "税后净现值（NPV）", "en-US": "After-Tax NPV"},
                    round(cand_npv, 4),
                    round(base_npv, 4),
                    round(inc_npv, 4),
                    cand_currency,
                ],
                [
                    {"zh-CN": "增量内部收益率（ΔIRR）", "en-US": "Incremental IRR"},
                    None,
                    None,
                    irr_pct,
                    "%",
                ],
                [
                    {"zh-CN": "增量 IRR 状态", "en-US": "Incremental IRR Status"},
                    None,
                    None,
                    inc_irr_status,
                    "-",
                ],
                [
                    {"zh-CN": "增量静态 / 动态回收期状态", "en-US": "Static / Dynamic Payback Status"},
                    None,
                    None,
                    f"{inc_static_status} / {inc_dyn_status}",
                    "-",
                ],
                [
                    {"zh-CN": "外购能源净节省量（基 - 改）", "en-US": "Net Purchased Energy Saved"},
                    round(cand_energy_kwh, 6) if cand_energy_kwh is not None else None,
                    round(base_energy_kwh, 6) if base_energy_kwh is not None else None,
                    inc_energy_saved_kwh,
                    "kWh",
                ],
            ],
        },
        {
            "id": "annual_cashflow_comparison",
            "title": {
                "zh-CN": "逐年独立与增量税后净现金流明细",
                "en-US": "Annual Standalone & Incremental After-Tax Cashflows",
            },
            "columns": [
                {"id": "period", "label": {"zh-CN": "期序", "en-US": "Period"}},
                {
                    "id": "candidate_cf",
                    "label": {
                        "zh-CN": f"{cand_label}（独立）",
                        "en-US": f"{cand_label} (Standalone)",
                    },
                    "unit": cand_currency,
                },
                {
                    "id": "baseline_cf",
                    "label": {
                        "zh-CN": f"{base_label}（独立）",
                        "en-US": f"{base_label} (Standalone)",
                    },
                    "unit": cand_currency,
                },
                {
                    "id": "incremental_cf",
                    "label": {"zh-CN": "增量 ΔCF", "en-US": "Incremental ΔCF"},
                    "unit": cand_currency,
                },
                {
                    "id": "cum_discounted_cf",
                    "label": {"zh-CN": "累计折现 ΔCF", "en-US": "Cum. Discounted ΔCF"},
                    "unit": cand_currency,
                },
            ],
            "rows": [
                [
                    t,
                    round(cand_cf[t], 4),
                    round(base_cf[t], 4),
                    round(inc_cf[t], 4),
                    cum_disc[t],
                ]
                for t in years
            ],
        },
    ]
    if all_carriers:
        tables.append(
            {
                "id": "purchased_energy_by_carrier",
                "title": {
                    "zh-CN": "分载体外购能源净节省明细",
                    "en-US": "Purchased Energy Net Savings by Carrier",
                },
                "columns": [
                    {"id": "carrier", "label": {"zh-CN": "能源载体", "en-US": "Carrier"}},
                    {"id": "candidate_kwh", "label": {"zh-CN": cand_label, "en-US": cand_label}, "unit": "kWh"},
                    {"id": "baseline_kwh", "label": {"zh-CN": base_label, "en-US": base_label}, "unit": "kWh"},
                    {"id": "saved_kwh", "label": {"zh-CN": "净节省（基 - 改）", "en-US": "Saved (Base - Cand)"}, "unit": "kWh"},
                    {"id": "unit", "label": {"zh-CN": "单位", "en-US": "Unit"}},
                ],
                "rows": [
                    [
                        c,
                        round(cand_energy_by_carrier[c], 6) if c in cand_energy_by_carrier else None,
                        round(base_energy_by_carrier[c], 6) if c in base_energy_by_carrier else None,
                        saved_by_carrier_kwh[c],
                        "kWh",
                    ]
                    for c in all_carriers
                ],
            }
        )

    report: dict[str, Any] = {
        "schema": "ies.evaluation-report",
        "schema_version": "1.0.0",
        "title": {
            "zh-CN": f"技改增量财务评价（{cand_label} vs {base_label}）",
            "en-US": f"Retrofit Incremental Financial Evaluation ({cand_label} vs {base_label})",
        },
        "evaluator": EVALUATOR_REF,
        "summary": {
            "zh-CN": (
                f"基于统一原始折现率 {discount_rate * 100:.2f}% 与双方独立计税原始现金流求差，"
                f"增量税后净现值 ΔNPV = {inc_npv:,.2f} {cand_currency}，"
                f"增量建设投资 ΔCAPEX = {inc_capex:,.2f} {cand_currency}，"
                f"增量 IRR 状态 = {inc_irr_status}{energy_note_zh}。{legacy_disclosure_zh}"
            ),
            "en-US": (
                f"Computed from standalone after-tax cashflows at shared original discount rate "
                f"{discount_rate * 100:.2f}%: ΔNPV = {inc_npv:,.2f} {cand_currency}, "
                f"ΔCAPEX = {inc_capex:,.2f} {cand_currency}, ΔIRR status = {inc_irr_status}"
                f"{energy_note_en}.{legacy_disclosure_en}"
            ),
        },
        "metrics": [
            {
                "id": "incremental_npv",
                "label": {"zh-CN": "增量税后净现值（ΔNPV）", "en-US": "Incremental After-Tax NPV"},
                "value": round(inc_npv, 4),
                "unit": cand_currency,
            },
            {
                "id": "incremental_irr",
                "label": {"zh-CN": "增量内部收益率（ΔIRR）", "en-US": "Incremental IRR"},
                "value": irr_pct,
                "unit": "%",
            },
            {
                "id": "incremental_static_payback",
                "label": {"zh-CN": "增量静态投资回收期", "en-US": "Incremental Static Payback"},
                "value": inc_static_pb,
                "unit": "a",
            },
            {
                "id": "incremental_dynamic_payback",
                "label": {"zh-CN": "增量动态投资回收期", "en-US": "Incremental Dynamic Payback"},
                "value": inc_dyn_pb,
                "unit": "a",
            },
            {
                "id": "incremental_capex",
                "label": {"zh-CN": "增量建设投资（ΔCAPEX）", "en-US": "Incremental CAPEX"},
                "value": round(inc_capex, 4),
                "unit": cand_currency,
            },
            {
                "id": "candidate_standalone_npv",
                "label": {"zh-CN": f"{cand_label}独立税后净现值", "en-US": f"{cand_label} Standalone NPV"},
                "value": round(cand_npv, 4),
                "unit": cand_currency,
            },
            {
                "id": "baseline_standalone_npv",
                "label": {"zh-CN": f"{base_label}独立税后净现值", "en-US": f"{base_label} Standalone NPV"},
                "value": round(base_npv, 4),
                "unit": cand_currency,
            },
            {
                "id": "net_co2_reduction_tonnes",
                "label": {"zh-CN": "评价期碳排净减排量", "en-US": "Net CO2 Reduction"},
                "value": net_co2_reduction,
                "unit": "tCO2",
            },
            {
                "id": "incremental_purchased_energy_saved_kwh",
                "label": {"zh-CN": "技改外购能源净节省量", "en-US": "Net Purchased Energy Saved"},
                "value": inc_energy_saved_kwh,
                "unit": "kWh",
            },
        ],
        "charts": [
            {
                "id": "annual_incremental_cashflow",
                "title": {
                    "zh-CN": "逐年增量税后净现金流（ΔCF）",
                    "en-US": "Annual Incremental After-Tax Cashflow (ΔCF)",
                },
                "x_label": {"zh-CN": "评价期序号", "en-US": "Evaluation Period"},
                "y_label": {"zh-CN": "净现金流", "en-US": "Net Cashflow"},
                "y_unit": cand_currency,
                "chart_type": "bar",
                "x_values": years,
                "series": [
                    {
                        "id": "incremental_cf",
                        "label": {"zh-CN": "增量净现金流 ΔCF", "en-US": "Incremental Cashflow ΔCF"},
                        "unit": cand_currency,
                        "values": [round(v, 4) for v in inc_cf],
                    },
                    {
                        "id": "cumulative_discounted_cf",
                        "label": {
                            "zh-CN": "累计折现增量现金流",
                            "en-US": "Cumulative Discounted Incremental CF",
                        },
                        "unit": cand_currency,
                        "values": cum_disc,
                    },
                ],
            }
        ],
        "tables": tables,
        "extensions": {
            "ies.incremental_finance": {
                "currency": cand_currency,
                "discount_rate": str(cand_rate_dec),
                "construction_period": cand_horizon[0],
                "operation_years": cand_horizon[1],
                "evaluation_years": cand_horizon[2],
                "incremental_irr_status": inc_irr_status,
                "incremental_static_payback_status": inc_static_status,
                "incremental_dynamic_payback_status": inc_dyn_status,
                "candidate_bypassed_legacy_difference": cand_bypassed_diff,
                "baseline_bypassed_legacy_difference": base_bypassed_diff,
                "candidate_purchased_energy_kwh": cand_energy_kwh,
                "baseline_purchased_energy_kwh": base_energy_kwh,
                "incremental_purchased_energy_saved_kwh": inc_energy_saved_kwh,
                "purchased_energy_state": purchased_energy_state,
                "purchased_energy_saved_by_carrier_kwh": saved_by_carrier_kwh,
            }
        },
    }

    (work_out / "evaluation_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
