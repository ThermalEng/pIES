"""Official `ies.data_generator.park_coldstart_load@1.0.0` plugin (zero SDK dependency).

Synthesizes calendar-aligned multi-energy (electricity, heat, cooling) load series
from an enterprise roster, industry shift templates, park simultaneity factor,
and phased occupancy rates. Supports optional 12-month historical energy/peak
bill arrays and records per-month deviation verification summaries in `# note.*`.
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta
from pathlib import Path

# 24-hour normalized weekday profiles (index = hour 0..23) per industry template.
_WEEKDAY_ELECTRIC: dict[str, tuple[float, ...]] = {
    "single_shift_manufacturing": (
        0.18, 0.18, 0.18, 0.18, 0.18, 0.20, 0.30, 0.60,
        0.92, 0.98, 1.00, 0.96, 0.72, 0.94, 0.98, 0.95,
        0.88, 0.55, 0.30, 0.22, 0.20, 0.18, 0.18, 0.18,
    ),
    "two_shift_manufacturing": (
        0.25, 0.24, 0.24, 0.24, 0.25, 0.30, 0.55, 0.88,
        0.96, 1.00, 0.98, 0.95, 0.82, 0.95, 0.98, 0.96,
        0.92, 0.88, 0.92, 0.94, 0.90, 0.82, 0.65, 0.35,
    ),
    "continuous_process": (
        0.86, 0.86, 0.86, 0.86, 0.87, 0.88, 0.92, 0.95,
        0.98, 1.00, 1.00, 0.99, 0.97, 0.98, 1.00, 0.99,
        0.97, 0.95, 0.94, 0.92, 0.90, 0.89, 0.88, 0.87,
    ),
    "office_rd": (
        0.15, 0.15, 0.15, 0.15, 0.15, 0.16, 0.22, 0.45,
        0.82, 0.96, 1.00, 0.95, 0.68, 0.88, 0.96, 0.94,
        0.86, 0.62, 0.38, 0.25, 0.20, 0.17, 0.16, 0.15,
    ),
    "cold_chain_logistics": (
        0.65, 0.64, 0.63, 0.63, 0.64, 0.68, 0.78, 0.88,
        0.94, 0.98, 1.00, 0.98, 0.92, 0.95, 0.98, 0.96,
        0.92, 0.86, 0.80, 0.75, 0.72, 0.70, 0.68, 0.66,
    ),
    "data_center": (
        0.88, 0.87, 0.86, 0.86, 0.87, 0.88, 0.90, 0.93,
        0.96, 0.99, 1.00, 0.99, 0.97, 0.98, 1.00, 0.99,
        0.98, 0.96, 0.95, 0.94, 0.93, 0.92, 0.90, 0.89,
    ),
}

_WEEKEND_MULT: dict[str, float] = {
    "single_shift_manufacturing": 0.35,
    "two_shift_manufacturing": 0.55,
    "continuous_process": 0.96,
    "office_rd": 0.25,
    "cold_chain_logistics": 0.85,
    "data_center": 0.94,
}

# Monthly seasonal multipliers (Jan..Dec) for heat and cooling by template type.
_HEAT_MONTH_HVAC: tuple[float, ...] = (
    1.00, 0.92, 0.65, 0.25, 0.05, 0.00, 0.00, 0.00, 0.08, 0.32, 0.72, 0.96,
)
_HEAT_MONTH_PROCESS: tuple[float, ...] = (
    1.00, 0.98, 0.94, 0.90, 0.88, 0.86, 0.86, 0.86, 0.88, 0.92, 0.96, 0.99,
)
_COOL_MONTH_HVAC: tuple[float, ...] = (
    0.00, 0.00, 0.05, 0.22, 0.52, 0.82, 1.00, 0.98, 0.72, 0.30, 0.06, 0.00,
)
_COOL_MONTH_STEADY: tuple[float, ...] = (
    0.65, 0.66, 0.72, 0.78, 0.86, 0.94, 1.00, 0.99, 0.90, 0.80, 0.72, 0.66,
)


def _hourly_factor(profile: tuple[float, ...], hour_float: float) -> float:
    h0 = int(math.floor(hour_float)) % 24
    h1 = (h0 + 1) % 24
    frac = hour_float - math.floor(hour_float)
    return profile[h0] * (1.0 - frac) + profile[h1] * frac


def _format_bill_check(
    label: str,
    synth_monthly: list[float],
    bill_monthly: list[float],
    *,
    is_peak: bool = False,
) -> dict[str, str]:
    pct_parts: list[str] = []
    abs_devs: list[float] = []
    for m_idx in range(12):
        s_val = synth_monthly[m_idx]
        b_val = bill_monthly[m_idx]
        if b_val > 1e-9:
            dev = (s_val - b_val) / b_val * 100.0
            abs_devs.append(abs(dev))
            pct_parts.append(f"M{m_idx + 1}:{dev:+.1f}%")
        else:
            pct_parts.append(f"M{m_idx + 1}:n/a")

    notes: dict[str, str] = {
        f"bill_check_{label}_monthly_pct": ", ".join(pct_parts),
    }
    if is_peak:
        synth_ann = max(synth_monthly) if synth_monthly else 0.0
        bill_ann = max(bill_monthly) if bill_monthly else 0.0
        summary_kind = "annual_peak"
    else:
        synth_ann = sum(synth_monthly)
        bill_ann = sum(bill_monthly)
        summary_kind = "annual_total"
    if bill_ann > 1e-9:
        ann_dev = (synth_ann - bill_ann) / bill_ann * 100.0
        notes[f"bill_check_{label}_{summary_kind}_pct"] = (
            f"{ann_dev:+.2f}% (synth={synth_ann:.1f}, bill={bill_ann:.1f})"
        )
    else:
        notes[f"bill_check_{label}_{summary_kind}_pct"] = "n/a (bill=0)"
    notes[f"bill_check_{label}_max_abs_pct"] = (
        f"{max(abs_devs):.2f}%" if abs_devs else "n/a"
    )
    return notes


def main() -> int:
    work_in = Path(os.environ.get("PIES_WORK_IN", "/work/in"))
    work_out = Path(os.environ.get("PIES_WORK_OUT", "/work/out"))
    work_out.mkdir(parents=True, exist_ok=True)

    context = json.loads((work_in / "context.json").read_text(encoding="utf-8"))
    params_path = work_in / "parameters.json"
    params = json.loads(params_path.read_text(encoding="utf-8")) if params_path.is_file() else {}

    baseline = context["project_baseline"]
    expected = context["expected_output"]
    resolution = str(expected["resolution"])
    source_mode = str(expected["source_mode"])
    output_csv_id = str(context["output_csv_dataset_id"])
    start_year = int(baseline["start_year"])
    step_hours = float(baseline["step_duration_hours"])
    horizon = int(baseline["horizon_point_count"])

    enterprises = params.get("enterprises") or []
    if not enterprises:
        raise ValueError("enterprises must contain at least one enterprise entry")

    simultaneity_factor = float(params.get("simultaneity_factor", 0.85))
    raw_occ = params.get("phased_occupancy_rates")
    occupancy_rates: list[float] = (
        [float(x) for x in raw_occ] if isinstance(raw_occ, list) and len(raw_occ) > 0 else [1.0]
    )
    annual_growth_rate = float(params.get("annual_growth_rate", 0.0))

    t0 = datetime(start_year, 1, 1, 0, 0)
    step_delta = timedelta(minutes=int(round(step_hours * 60)))

    elec_vals: list[float] = []
    heat_vals: list[float] = []
    cool_vals: list[float] = []

    yr1_elec_kwh = [0.0] * 12
    yr1_elec_peak = [0.0] * 12
    yr1_heat_kwh = [0.0] * 12
    yr1_cool_kwh = [0.0] * 12
    yr1_heat_peak = 0.0
    yr1_cool_peak = 0.0

    for step in range(horizon):
        dt = t0 + step * step_delta
        op_year = (dt.year - start_year) + 1
        month_idx = dt.month - 1
        hour_float = dt.hour + dt.minute / 60.0
        is_weekday = dt.weekday() < 5

        occ_idx = min(max(op_year - 1, 0), len(occupancy_rates) - 1)
        occ_mult = occupancy_rates[occ_idx]
        growth_mult = (1.0 + annual_growth_rate) ** max(op_year - 1, 0)
        park_mult = simultaneity_factor * occ_mult * growth_mult

        e_sum = 0.0
        h_sum = 0.0
        c_sum = 0.0

        for ent in enterprises:
            entry_year = int(ent.get("entry_year", 1))
            if op_year < entry_year:
                continue
            ramp_years = max(1, int(ent.get("ramp_years", 1)))
            ramp_mult = min(1.0, (op_year - entry_year + 1) / float(ramp_years))

            tpl = str(ent.get("industry_template", "two_shift_manufacturing"))
            profile = _WEEKDAY_ELECTRIC.get(tpl, _WEEKDAY_ELECTRIC["two_shift_manufacturing"])
            wd_factor = 1.0 if is_weekday else _WEEKEND_MULT.get(tpl, 0.5)
            shape = _hourly_factor(profile, hour_float) * wd_factor

            peak_e = float(ent.get("peak_electric_kw", 0.0))
            peak_h = float(ent.get("peak_heat_kw", 0.0))
            peak_c = float(ent.get("peak_cooling_kw", 0.0))

            # Mild summer/winter electric seasonal modulation
            elec_season = 1.0 + 0.08 * math.cos(2.0 * math.pi * (dt.timetuple().tm_yday - 200.0) / 365.0)
            if tpl in ("continuous_process", "data_center"):
                elec_season = 1.0

            heat_season = (
                _HEAT_MONTH_PROCESS[month_idx]
                if tpl == "continuous_process"
                else _HEAT_MONTH_HVAC[month_idx]
            )
            cool_season = (
                _COOL_MONTH_STEADY[month_idx]
                if tpl in ("cold_chain_logistics", "data_center")
                else _COOL_MONTH_HVAC[month_idx]
            )

            e_sum += peak_e * shape * elec_season * ramp_mult
            h_sum += peak_h * shape * heat_season * ramp_mult
            c_sum += peak_c * shape * cool_season * ramp_mult

        e_val = max(0.0, e_sum * park_mult)
        h_val = max(0.0, h_sum * park_mult)
        c_val = max(0.0, c_sum * park_mult)

        elec_vals.append(e_val)
        heat_vals.append(h_val)
        cool_vals.append(c_val)

        if op_year == 1:
            yr1_elec_kwh[month_idx] += e_val * step_hours
            if e_val > yr1_elec_peak[month_idx]:
                yr1_elec_peak[month_idx] = e_val
            yr1_heat_kwh[month_idx] += h_val * step_hours
            yr1_cool_kwh[month_idx] += c_val * step_hours
            if h_val > yr1_heat_peak:
                yr1_heat_peak = h_val
            if c_val > yr1_cool_peak:
                yr1_cool_peak = c_val

    notes: dict[str, str] = {
        "synthetic": "true",
        "generator": "ies.data_generator.park_coldstart_load@1.0.0",
        "enterprise_count": str(len(enterprises)),
        "simultaneity_factor": f"{simultaneity_factor:.4f}",
        "phased_occupancy_rates": ", ".join(f"{r:.3f}" for r in occupancy_rates),
        "annual_growth_rate": f"{annual_growth_rate:.4f}",
        "year1_electric_total_kwh": f"{sum(yr1_elec_kwh):.2f}",
        "year1_electric_peak_kw": f"{(max(yr1_elec_peak) if yr1_elec_peak else 0.0):.2f}",
        "year1_heat_total_kwh": f"{sum(yr1_heat_kwh):.2f}",
        "year1_heat_peak_kw": f"{yr1_heat_peak:.2f}",
        "year1_cooling_total_kwh": f"{sum(yr1_cool_kwh):.2f}",
        "year1_cooling_peak_kw": f"{yr1_cool_peak:.2f}",
        "assumptions": (
            "Synthetic cold-start multi-energy load from industry shift templates; "
            "calibrate against metered utility bills before final investment decision."
        ),
    }

    bill_checks_run = 0
    for param_key, label, synth_arr, is_peak in (
        ("monthly_bill_electric_kwh", "electric_kwh", yr1_elec_kwh, False),
        ("monthly_bill_electric_peak_kw", "electric_peak_kw", yr1_elec_peak, True),
        ("monthly_bill_heat_kwh", "heat_kwh", yr1_heat_kwh, False),
        ("monthly_bill_cooling_kwh", "cooling_kwh", yr1_cool_kwh, False),
    ):
        bill_raw = params.get(param_key)
        if isinstance(bill_raw, list) and len(bill_raw) == 12:
            bill_vals = [float(x) for x in bill_raw]
            notes.update(_format_bill_check(label, synth_arr, bill_vals, is_peak=is_peak))
            bill_checks_run += 1

    if bill_checks_run == 0:
        notes["bill_check_status"] = "not_provided (no historical 12-month bill arrays supplied)"
    else:
        notes["bill_check_status"] = f"checked ({bill_checks_run} monthly bill array(s) verified against Year 1)"

    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {output_csv_id}",
        f"# source_mode: {source_mode}",
        f"# resolution: {resolution}",
        "# unit.electricity_demand: kW",
        "# unit.heat_demand: kW",
        "# unit.cooling_demand: kW",
    ]
    for key in sorted(notes):
        lines.append(f"# note.{key}: {notes[key]}")
    lines.append("step,electricity_demand,heat_demand,cooling_demand")
    for step in range(horizon):
        lines.append(f"{step},{elec_vals[step]:.4f},{heat_vals[step]:.4f},{cool_vals[step]:.4f}")

    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
