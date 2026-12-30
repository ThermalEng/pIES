"""Official `ies.data_generator.tmy_renewable_pu@1.0.0` plugin (zero SDK dependency).

Generates calendar-aligned PV (`pv_unit_output`, kW/kWp) and wind (`wind_capacity_factor`, 1)
per-unit output profiles using either optional upstream EPW-converted weather series or
offline representative TMY station matching from site lat/lon coordinates. Applies tilt/azimuth
transposition, cell temperature derating, and altitude air-density derating, disclosing full
station matching and derating metadata in `# note.*` headers.
"""

from __future__ import annotations

import calendar
import csv
import io
import json
import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path


@dataclass(frozen=True)
class RepresentativeStation:
    name: str
    wmo: str
    lat: float
    lon: float
    elevation_m: float
    data_year: str
    annual_ghi_kwh_m2: float
    mean_temp_c: float
    temp_amp_c: float
    mean_wind_10m_ms: float
    wind_season_amp: float


# Offline representative TMY station catalog (zero network dependency).
_STATIONS: tuple[RepresentativeStation, ...] = (
    RepresentativeStation("Beijing", "545110", 39.90, 116.40, 55.0, "CSWD-TMY-2005-2020", 1420.0, 12.8, 14.5, 2.7, 0.25),
    RepresentativeStation("Tianjin", "545270", 39.10, 117.20, 5.0, "CSWD-TMY-2005-2020", 1410.0, 13.0, 14.2, 3.1, 0.22),
    RepresentativeStation("Shanghai", "583620", 31.23, 121.47, 7.0, "CSWD-TMY-2005-2020", 1290.0, 16.8, 11.5, 3.4, 0.18),
    RepresentativeStation("Nanjing", "582380", 32.06, 118.80, 15.0, "CSWD-TMY-2005-2020", 1280.0, 16.0, 12.4, 2.6, 0.18),
    RepresentativeStation("Suzhou", "583570", 31.30, 120.62, 6.0, "CSWD-TMY-2005-2020", 1285.0, 16.5, 11.8, 3.0, 0.18),
    RepresentativeStation("Hangzhou", "584570", 30.27, 120.15, 43.0, "CSWD-TMY-2005-2020", 1240.0, 17.0, 11.6, 2.5, 0.16),
    RepresentativeStation("Ningbo", "585620", 29.87, 121.55, 5.0, "CSWD-TMY-2005-2020", 1270.0, 17.2, 11.0, 3.5, 0.20),
    RepresentativeStation("Guangzhou", "592870", 23.13, 113.26, 42.0, "CSWD-TMY-2005-2020", 1310.0, 22.4, 7.6, 2.4, 0.15),
    RepresentativeStation("Shenzhen", "594930", 22.54, 114.06, 18.0, "CSWD-TMY-2005-2020", 1360.0, 23.0, 6.9, 3.1, 0.18),
    RepresentativeStation("Fuzhou", "588470", 26.07, 119.30, 85.0, "CSWD-TMY-2005-2020", 1300.0, 20.1, 9.2, 3.0, 0.20),
    RepresentativeStation("Xiamen", "591340", 24.48, 118.09, 139.0, "CSWD-TMY-2005-2020", 1400.0, 21.0, 7.8, 3.6, 0.22),
    RepresentativeStation("Chengdu", "562940", 30.67, 104.07, 506.0, "CSWD-TMY-2005-2020", 1040.0, 16.5, 9.5, 1.8, 0.14),
    RepresentativeStation("Deyang", "561980", 31.13, 104.40, 491.0, "CSWD-TMY-2005-2020", 1060.0, 16.3, 9.7, 1.9, 0.14),
    RepresentativeStation("Chongqing", "575160", 29.56, 106.55, 259.0, "CSWD-TMY-2005-2020", 1020.0, 18.5, 10.2, 1.7, 0.14),
    RepresentativeStation("Wuhan", "574940", 30.59, 114.31, 23.0, "CSWD-TMY-2005-2020", 1250.0, 17.1, 12.6, 2.5, 0.17),
    RepresentativeStation("Changsha", "576870", 28.23, 112.94, 68.0, "CSWD-TMY-2005-2020", 1180.0, 17.6, 11.8, 2.4, 0.16),
    RepresentativeStation("Zhengzhou", "570830", 34.75, 113.62, 111.0, "CSWD-TMY-2005-2020", 1370.0, 14.8, 13.5, 2.6, 0.20),
    RepresentativeStation("Xian", "570360", 34.34, 108.94, 398.0, "CSWD-TMY-2005-2020", 1310.0, 14.2, 13.2, 2.3, 0.18),
    RepresentativeStation("Qingdao", "548570", 36.07, 120.38, 77.0, "CSWD-TMY-2005-2020", 1410.0, 13.1, 12.4, 4.3, 0.22),
    RepresentativeStation("Shenyang", "543420", 41.80, 123.43, 49.0, "CSWD-TMY-2005-2020", 1430.0, 8.5, 17.8, 3.2, 0.24),
    RepresentativeStation("Changchun", "541610", 43.82, 125.32, 238.0, "CSWD-TMY-2005-2020", 1440.0, 6.2, 19.2, 3.8, 0.26),
    RepresentativeStation("Harbin", "509530", 45.80, 126.53, 143.0, "CSWD-TMY-2005-2020", 1390.0, 4.5, 20.5, 3.5, 0.25),
    RepresentativeStation("Ordos", "535430", 39.61, 109.78, 1380.0, "CSWD-TMY-2005-2020", 1680.0, 7.6, 16.5, 4.6, 0.28),
    RepresentativeStation("Lanzhou", "528890", 36.06, 103.83, 1518.0, "CSWD-TMY-2005-2020", 1560.0, 10.2, 14.0, 2.5, 0.20),
    RepresentativeStation("Hami", "522030", 42.83, 93.51, 738.0, "CSWD-TMY-2005-2020", 1790.0, 10.5, 18.2, 4.8, 0.30),
    RepresentativeStation("Urumqi", "514630", 43.82, 87.62, 935.0, "CSWD-TMY-2005-2020", 1540.0, 7.8, 18.0, 3.6, 0.24),
    RepresentativeStation("Kunming", "567780", 25.04, 102.71, 1892.0, "CSWD-TMY-2005-2020", 1580.0, 15.5, 5.8, 2.8, 0.26),
    RepresentativeStation("Lhasa", "555910", 29.65, 91.17, 3650.0, "CSWD-TMY-2005-2020", 2020.0, 8.6, 8.8, 2.6, 0.22),
    RepresentativeStation("Haikou", "597580", 20.04, 110.20, 64.0, "CSWD-TMY-2005-2020", 1520.0, 24.4, 5.4, 3.3, 0.20),
    RepresentativeStation("Berlin", "103840", 52.52, 13.40, 34.0, "IWEC-TMY-2001-2018", 1060.0, 9.9, 9.6, 3.8, 0.22),
    RepresentativeStation("Tokyo", "476620", 35.68, 139.65, 40.0, "IWEC-TMY-2001-2018", 1320.0, 15.8, 10.2, 3.3, 0.18),
    RepresentativeStation("LosAngeles", "722950", 33.94, -118.40, 38.0, "TMY3-1991-2005", 1850.0, 17.5, 4.2, 3.5, 0.16),
    RepresentativeStation("Riyadh", "404380", 24.71, 46.68, 612.0, "IWEC-TMY-2001-2018", 2150.0, 26.2, 11.2, 3.6, 0.18),
)


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _match_station(lat: float, lon: float) -> tuple[RepresentativeStation, float]:
    best = _STATIONS[0]
    best_dist = _haversine_km(lat, lon, best.lat, best.lon)
    for st in _STATIONS[1:]:
        d = _haversine_km(lat, lon, st.lat, st.lon)
        if d < best_dist:
            best = st
            best_dist = d
    return best, best_dist


def _read_ref_column(work_in: Path, refs: list[dict], param_name: str) -> list[float] | None:
    for ref in refs:
        if ref.get("param_path") == param_name or ref.get("slot") == param_name:
            rel_path = str(ref["input_path"])
            col_name = str(ref["column"])
            csv_path = work_in / rel_path
            raw_text = csv_path.read_text(encoding="utf-8")
            reader = csv.DictReader(
                line for line in io.StringIO(raw_text) if line.strip() and not line.lstrip().startswith("#")
            )
            return [float(row[col_name]) for row in reader]
    return None


def _solar_poa_w_m2(
    ghi: float,
    lat_deg: float,
    tilt_deg: float,
    azimuth_deg: float,
    doy: int,
    hour_local: float,
) -> float:
    if ghi <= 0.0:
        return 0.0
    lat = math.radians(lat_deg)
    tilt = math.radians(tilt_deg)
    decl = math.radians(23.45 * math.sin(2.0 * math.pi * (284 + doy) / 365.0))
    hour_angle = math.radians(15.0 * (hour_local - 12.0))

    cos_z = math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(hour_angle)
    if cos_z <= 0.02:
        return ghi * (1.0 + math.cos(tilt)) / 2.0

    # Erbs-like diffuse fraction approximation from clearness index kt
    i0 = 1367.0 * (1.0 + 0.033 * math.cos(2.0 * math.pi * doy / 365.0))
    kt = min(1.0, max(0.0, ghi / (i0 * cos_z)))
    if kt <= 0.22:
        df = 1.0 - 0.09 * kt
    elif kt <= 0.80:
        df = 0.9511 - 0.1604 * kt + 4.388 * kt**2 - 16.638 * kt**3 + 12.336 * kt**4
    else:
        df = 0.165
    df = min(1.0, max(0.12, df))

    dhi = ghi * df
    beam_h = ghi - dhi

    # Angle of incidence on tilted surface (0 deg = South in NH)
    az = math.radians(azimuth_deg)
    cos_inc = (
        math.sin(decl) * math.sin(lat) * math.cos(tilt)
        - math.sin(decl) * math.cos(lat) * math.sin(tilt) * math.cos(az)
        + math.cos(decl) * math.cos(lat) * math.cos(tilt) * math.cos(hour_angle)
        + math.cos(decl) * math.sin(lat) * math.sin(tilt) * math.cos(az) * math.cos(hour_angle)
        + math.cos(decl) * math.sin(tilt) * math.sin(az) * math.sin(hour_angle)
    )
    rb = min(2.5, max(0.0, cos_inc / max(cos_z, 0.12)))
    poa_beam = beam_h * rb
    poa_diff = dhi * (1.0 + math.cos(tilt)) / 2.0
    poa_ground = ghi * 0.20 * (1.0 - math.cos(tilt)) / 2.0
    return max(0.0, poa_beam + poa_diff + poa_ground)


def _synth_tmy_step(
    station: RepresentativeStation,
    lat_deg: float,
    doy: int,
    year_days: int,
    hour_local: float,
    step_idx: int,
) -> tuple[float, float, float]:
    """Synthesize deterministic TMY (ghi W/m², temp °C, wind_10m m/s) for one step."""
    lat = math.radians(lat_deg)
    decl = math.radians(23.45 * math.sin(2.0 * math.pi * (284 + doy) / 365.0))
    hour_angle = math.radians(15.0 * (hour_local - 12.0))
    cos_z = math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(hour_angle)

    # Calibrate synthetic clearness so annual integral matches station.annual_ghi_kwh_m2
    if cos_z > 0.0:
        # Deterministic synoptic weather wave (3-day and 7-day cloud modulation)
        cloud_wave = 0.86 + 0.10 * math.sin(2.0 * math.pi * doy / 7.3 + 0.5) + 0.04 * math.cos(2.0 * math.pi * doy / 3.1)
        scale = station.annual_ghi_kwh_m2 / 1450.0
        ghi = max(0.0, 960.0 * scale * (cos_z**1.12) * cloud_wave)
    else:
        ghi = 0.0

    # Ambient dry-bulb temperature (°C)
    phase = 2.0 * math.pi * (doy - 200.0) / float(year_days)
    diurnal = 4.5 * math.cos(2.0 * math.pi * (hour_local - 15.0) / 24.0)
    temp_c = station.mean_temp_c + station.temp_amp_c * math.cos(phase) + diurnal

    # 10m wind speed (m/s) with seasonal + diurnal + synoptic variation
    wind_season = 1.0 + station.wind_season_amp * math.cos(2.0 * math.pi * (doy - 95.0) / float(year_days))
    wind_diurnal = 1.0 + 0.18 * math.cos(2.0 * math.pi * (hour_local - 14.5) / 24.0)
    wind_synoptic = 1.0 + 0.28 * math.sin(2.0 * math.pi * (step_idx / 96.0) + 0.7)
    wind_10m = max(0.2, station.mean_wind_10m_ms * wind_season * wind_diurnal * wind_synoptic)
    return ghi, temp_c, wind_10m


def _wind_power_curve_cf(
    v_eff: float,
    cut_in: float,
    rated: float,
    cut_out: float,
) -> float:
    if v_eff < cut_in or v_eff >= cut_out:
        return 0.0
    if v_eff >= rated:
        return 1.0
    denom = rated**3 - cut_in**3
    if denom <= 1e-9:
        return 0.0
    return max(0.0, min(1.0, (v_eff**3 - cut_in**3) / denom))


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
    refs = context.get("resolved_references") or []

    lat_deg = float(params.get("latitude_deg", 31.23))
    lon_deg = float(params.get("longitude_deg", 121.47))
    site_elev_m = float(params.get("site_elevation_m", 50.0))

    pv_tilt = float(params.get("pv_tilt_deg", 28.0))
    pv_az = float(params.get("pv_azimuth_deg", 0.0))
    pv_temp_coeff = float(params.get("pv_temp_coeff_per_c", -0.0038))
    pv_noct = float(params.get("pv_noct_c", 45.0))
    pv_sys_derate = float(params.get("pv_system_derate", 0.85))

    wind_hub_m = float(params.get("wind_hub_height_m", 100.0))
    wind_anem_m = float(params.get("wind_anemometer_height_m", 10.0))
    wind_alpha = float(params.get("wind_shear_alpha", 0.14))
    wind_cut_in = float(params.get("wind_cut_in_ms", 3.0))
    wind_rated = float(params.get("wind_rated_ms", 11.5))
    wind_cut_out = float(params.get("wind_cut_out_ms", 25.0))
    wind_avail = float(params.get("wind_availability_derate", 0.95))

    station, station_dist_km = _match_station(lat_deg, lon_deg)
    alt_delta_m = site_elev_m - station.elevation_m

    # Air density ratio at site elevation (barometric scale height ~8500 m)
    rho_ratio = math.exp(-max(site_elev_m, -100.0) / 8500.0)
    # Mild high-altitude clear-sky PV boost (capped at +6%) when synthesizing offline
    alt_pv_boost = min(1.06, max(0.98, 1.0 + 0.015 * (max(site_elev_m, 0.0) / 1000.0)))
    shear_mult = (wind_hub_m / max(wind_anem_m, 0.5)) ** wind_alpha
    density_v_mult = rho_ratio ** (1.0 / 3.0)

    ext_ghi = _read_ref_column(work_in, refs, "ghi_source")
    ext_temp = _read_ref_column(work_in, refs, "temp_source")
    ext_wind = _read_ref_column(work_in, refs, "wind_speed_source")

    used_ext = [
        name
        for name, arr in (("ghi", ext_ghi), ("temp", ext_temp), ("wind", ext_wind))
        if arr is not None and len(arr) > 0
    ]
    weather_source = (
        f"upstream_epw_or_dataset ({','.join(used_ext)}) + offline_station_fallback"
        if 0 < len(used_ext) < 3
        else ("upstream_epw_or_dataset (ghi,temp,wind)" if len(used_ext) == 3 else "offline_tmy_representative_station")
    )

    t0 = datetime(start_year, 1, 1, 0, 0)
    step_delta = timedelta(minutes=int(round(step_hours * 60)))

    pv_out: list[float] = []
    wind_out: list[float] = []
    yr1_pv_eflh = 0.0
    yr1_wind_eflh = 0.0

    for step in range(horizon):
        dt = t0 + step * step_delta
        year_days = 366 if calendar.isleap(dt.year) else 365
        doy = dt.timetuple().tm_yday
        hour_mid = dt.hour + (dt.minute / 60.0) + (step_hours / 2.0)

        s_ghi, s_temp, s_wind = _synth_tmy_step(station, lat_deg, doy, year_days, hour_mid, step)
        if ext_ghi:
            ghi = max(0.0, ext_ghi[step % len(ext_ghi)])
            pv_alt_mult = 1.0
        else:
            ghi = s_ghi
            pv_alt_mult = alt_pv_boost
        temp_c = ext_temp[step % len(ext_temp)] if ext_temp else s_temp
        wind_ref = max(0.0, ext_wind[step % len(ext_wind)]) if ext_wind else s_wind

        poa = _solar_poa_w_m2(ghi, lat_deg, pv_tilt, pv_az, doy, hour_mid) * pv_alt_mult
        t_cell = temp_c + ((pv_noct - 20.0) / 800.0) * poa
        f_temp = max(0.5, 1.0 + pv_temp_coeff * (t_cell - 25.0))
        pv_pu = max(0.0, min(1.5, (poa / 1000.0) * f_temp * pv_sys_derate))

        v_hub = wind_ref * shear_mult
        v_eff = v_hub * density_v_mult
        wind_cf = max(0.0, min(1.0, _wind_power_curve_cf(v_eff, wind_cut_in, wind_rated, wind_cut_out) * wind_avail))

        pv_out.append(pv_pu)
        wind_out.append(wind_cf)

        if dt.year == start_year:
            yr1_pv_eflh += pv_pu * step_hours
            yr1_wind_eflh += wind_cf * step_hours

    notes: dict[str, str] = {
        "synthetic": "true",
        "generator": "ies.data_generator.tmy_renewable_pu@1.0.0",
        "site_coordinates": f"lat={lat_deg:.4f}, lon={lon_deg:.4f}, elev_m={site_elev_m:.1f}",
        "weather_source": weather_source,
        "matched_station": (
            f"{station.name} (WMO {station.wmo}, lat={station.lat:.2f}, "
            f"lon={station.lon:.2f}, elev_m={station.elevation_m:.1f})"
        ),
        "station_distance_km": f"{station_dist_km:.1f}",
        "station_altitude_delta_m": f"{alt_delta_m:+.1f}",
        "tmy_data_year": station.data_year,
        "derating_basis": (
            f"PV tilt={pv_tilt:.1f}deg az={pv_az:.1f}deg temp_coeff={pv_temp_coeff:.4f}/C "
            f"NOCT={pv_noct:.1f}C sys_derate={pv_sys_derate:.3f}; "
            f"Wind hub={wind_hub_m:.1f}m anem={wind_anem_m:.1f}m shear={wind_alpha:.2f} "
            f"rho_ratio={rho_ratio:.4f} avail={wind_avail:.3f}"
        ),
        "pv_equivalent_full_load_hours_yr1": f"{yr1_pv_eflh:.1f}",
        "wind_equivalent_full_load_hours_yr1": f"{yr1_wind_eflh:.1f}",
    }

    lines = [
        "# schema: ies.device-data",
        "# schema_version: 1.0.0",
        f"# dataset_id: {output_csv_id}",
        f"# source_mode: {source_mode}",
        f"# resolution: {resolution}",
        "# unit.pv_unit_output: kW/kWp",
        "# unit.wind_capacity_factor: 1",
    ]
    for key in sorted(notes):
        lines.append(f"# note.{key}: {notes[key]}")
    lines.append("step,pv_unit_output,wind_capacity_factor")
    for step in range(horizon):
        lines.append(f"{step},{pv_out[step]:.5f},{wind_out[step]:.5f}")

    (work_out / "output.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
