# Park Cold-Start Multi-Energy Load Synthesizer (`ies.data_generator.park_coldstart_load@1.0.0`)

Synthesizes calendar-aligned multi-energy (`electricity_demand`, `heat_demand`, `cooling_demand`, in `kW`) time series for greenfield or early-stage industrial parks lacking 8,760-hour metered profiles.

## Features
- **Enterprise roster & industry shift templates**: Supports `single_shift_manufacturing`, `two_shift_manufacturing`, `continuous_process`, `office_rd`, `cold_chain_logistics`, and `data_center`.
- **Diversity & phased ramp**: Applies park-level `simultaneity_factor`, per-enterprise `entry_year` / `ramp_years`, park-level `phased_occupancy_rates`, and `annual_growth_rate`.
- **Historical monthly bill check**: Optionally accepts 12-month historical utility bills (`monthly_bill_electric_kwh`, `monthly_bill_electric_peak_kw`, `monthly_bill_heat_kwh`, `monthly_bill_cooling_kwh`) and writes per-month percentage deviations and max/annual deviation summaries into `# note.*`.
- **Full synthetic disclosure**: Emits `# note.synthetic: true` and summary KPIs in `ies.device-data@1.0.0` headers.
