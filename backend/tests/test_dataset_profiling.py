from iesplan.dataset.profiling import profile_series


def profile(values, unit, *, mode="data_predict", start_year=2024, capacity_factor=False, window="peak_day"):
    return profile_series(
        values, unit=unit, resolution="30min", source_mode=mode, start_year=start_year,
        capacity_factor=capacity_factor, start=None, window=window,
    )


def test_power_integration_and_peak_window_preserve_a_single_spike():
    values = [0.0] * (48 * 8)
    values[350] = 4
    response = profile(values, "MW")
    assert response["summary"]["integrated_energy_kwh"] == 2000
    assert response["summary"]["maximum_step"] == 350
    assert response["start_step"] == 336
    assert response["values"] == values[336:]


def test_quantity_kind_and_affine_temperature():
    assert "equivalent_full_load_hours" not in profile([0.5, 1], "1")["summary"]
    assert profile([50, 100], "%", capacity_factor=True)["summary"]["equivalent_full_load_hours"] == 0.75
    assert profile([1000, 500], "W/m²")["summary"]["peak_sun_hours"] == 0.75
    temperature = profile([0, 20], "°C")
    assert temperature["summary"]["mean"] == 10
    assert "integrated_energy_kwh" not in temperature["summary"]


def test_monthly_buckets_respect_calendar_anchor_and_leap_day():
    year = [1.0] * (366 * 48)
    full = profile(year, "kWh", mode="data_full")
    assert full["monthly"][1] == {"month": "2024-02", "value": 29 * 48}
    assert profile(year, "kWh")["monthly"] == []
    assert profile(year[:365 * 48], "kWh", mode="data_repeat")["monthly"][1] == {
        "month": "02", "value": 28 * 48,
    }
